from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import json
import sqlite3

from src.data.policy_case import PolicyCase
from src.data.policy_store import PolicyStore
from src.policy.llm_client import Completion
from src.services.model_evaluation import Baseline, Corpus, Judgments, Prediction, Sample, evaluate, score_prediction
from src.services.policy_analysis import analyze_policy, review_hypothesis


class ModelEvaluationTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory(dir=Path(__file__).resolve().parents[1])
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.database = self.root / "policy.db"
        self.store = PolicyStore(self.database)
        self.case = PolicyCase("test", None, "置换补助", "doc-test", "", {"P001": "给予乘用车置换补助。"})
        self.evidence = {"doc_id": "doc-test", "paragraph_id": "P001", "quote": "给予乘用车置换补助"}
        self.candidate = {"industry_code": "801880", "relationship": "direct", "direction": "positive",
                          "mechanism": "置换补助降低购车成本。", "evidence": [self.evidence], "uncertainties": []}
        self.sample = Sample(
            event_id="test", doc_id="doc-test", snapshot_id=None, analysis_id="placeholder", split="test",
            event_type="consumption_support", type_paragraph_id="P001", industries={"801880": "P001"},
            tools=[{"label": "置换补助", "paragraph_id": "P001", "aliases": [["置换", "补助"]]}], targets=[],
        )

    def make_analysis(self, source="live"):
        extraction = {"event_type": "consumption_support", "policy_objectives": [],
                      "policy_tools": [{"text": "置换补助", "evidence": [self.evidence]}],
                      "target_entities": [], "conditions": [], "uncertainties": []}

        def completion(stage, messages):
            output = extraction if stage == "extract" else {"industry_hypotheses": [self.candidate]}
            return Completion(json.dumps(output), "request", "model", "stop", {}, 1)

        record = analyze_policy(self.store, self.case, completion, source=source, provider="test-provider", model="model")
        self.sample = self.sample.model_copy(update={"analysis_id": record["analysis_id"]})
        return record

    def evaluate(self, baselines=None, judgments=None):
        with patch("src.services.model_evaluation._read_case", return_value=(self.case, self.database)):
            return evaluate(Corpus(version="test-v1", samples=[self.sample]), self.root, baselines or {}, judgments or {})

    def test_draft_is_evaluated_even_after_a_rejected_candidate(self):
        record = self.make_analysis()
        review_hypothesis(self.store, self.case, record["analysis_id"], "H001", "rejected", "test", "rejection")
        before = self.database.read_bytes()
        report = self.evaluate()
        self.assertEqual(report["groups"]["B"]["industries"]["tp"], 1)
        self.assertEqual(report["groups"]["A"]["blocked"], 1)
        self.assertIsNone(report["groups"]["A"]["industries"]["micro_recall"]["value"])
        self.assertEqual(report["splits"]["test"]["paired"]["samples"], 0)
        self.assertEqual(self.database.read_bytes(), before)
        with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
            with PolicyStore(self.database, read_only=True).connect() as connection:
                connection.execute("DELETE FROM policy_analyses")

    def test_missing_or_fixture_archives_cannot_count_as_live(self):
        self.assertEqual(self.evaluate()["groups"]["B"]["blocked"], 1)
        self.make_analysis("fixture")
        with self.assertRaisesRegex(ValueError, "真实模型"):
            self.evaluate()

    def test_baseline_pair_requires_same_input_and_model_and_reports_missing_evidence(self):
        self.make_analysis()
        baseline = Baseline(
            input_sha256=self.evaluate()["samples"][0]["input_sha256"], provider="test-provider", model="model",
            raw_output="也可能涉及房地产。", calls=1,
            prediction=Prediction(industries=[{"industry_code": "801180", "text": "房地产可能受益。"}]),
        )
        result = self.evaluate({"test": baseline})
        paired = result["paired"]
        self.assertEqual(paired["samples"], 1)
        self.assertEqual(paired["groups"]["A"]["industries"]["micro_f1"]["value"], 0)
        self.assertEqual(result["samples"][0]["A"]["score"]["references"]["claims_without_valid_quote"], 1)
        self.assertEqual(self.evaluate({"test": baseline.model_copy(update={"prediction": None})})["groups"]["A"]["failed"], 1)
        for change, message in (({"model": "other"}, "模型"), ({"input_sha256": "0" * 64}, "哈希")):
            with self.assertRaisesRegex(ValueError, message):
                self.evaluate({"test": baseline.model_copy(update=change)})

    def test_forged_quote_and_partial_human_rating_do_not_count_as_support(self):
        prediction = Prediction(industries=[{"industry_code": "801880", "text": "置换补助降低购车成本。",
                                             "evidence": [{**self.evidence, "paragraph_id": "P002"}]}])
        score = score_prediction(self.sample, self.case, prediction, None)
        self.assertEqual(score["references"], {"exists": 0, "total": 1, "claims_without_valid_quote": 1})
        judgment = Judgments(reviewer="reviewer", prediction_sha256=score["prediction_sha256"],
                             evidence_support={"industries:1": True}, mechanism_quality={"industries:1": 0})
        with self.assertRaisesRegex(ValueError, "原文引文"):
            score_prediction(self.sample, self.case, prediction, judgment)
        with self.assertRaisesRegex(ValueError, "覆盖全部"):
            score_prediction(self.sample, self.case, prediction, judgment.model_copy(update={"evidence_support": {}}))
        valid = judgment.model_copy(update={"evidence_support": {"industries:1": False}})
        self.assertEqual(score_prediction(self.sample, self.case, prediction, valid)["manual"]["reviewer"], "reviewer")

    def test_duplicate_split_assignment_and_wrong_material_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "重复"):
            duplicate = self.sample.model_copy(update={"split": "development"})
            evaluate(Corpus(version="test", samples=[self.sample, duplicate]), self.root, {}, {})
        self.sample = self.sample.model_copy(update={"doc_id": "another-doc"})
        with self.assertRaisesRegex(ValueError, "材料版本"):
            self.evaluate()
