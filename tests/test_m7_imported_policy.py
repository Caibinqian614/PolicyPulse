import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from pydantic import ValidationError

from src.data.imported_cases import ImportedCase
from src.data.policy_case import imported_policy_input
from src.data.policy_import import PublicationClue, Segment
from src.data.policy_store import PolicyStore
from src.policy.llm_client import Completion
from src.policy.prompts import build_messages
from src.policy.schemas import IMPORTED_INDUSTRIES, ImportedIndustryHypothesis, validate_stage
from src.services.policy_analysis import analyze_policy, review_hypothesis, reviewed_industry_handoff
from src.services.research_workspace import load_case_analysis, run_reviewed_study


class ImportedPolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(prefix=".m7-test-", dir=Path(__file__).resolve().parents[1])
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = PolicyStore(self.root / "policy.db")
        self.case = imported_policy_input(ImportedCase(
            "case-a", "doc-a", "消费品更新", "pdf", "policy.pdf", "", "",
            (Segment("P001", "支持汽车以旧换新。", 2), Segment("P002", "对符合条件的家用电器提供补贴。", 3)),
            PublicationClue(), "", "", "unknown", "",
        ))
        self.ref = {"doc_id": self.case.doc_id, "paragraph_id": "P001", "quote": "汽车以旧换新"}
        self.hyp = {
            "industry_code": "801880", "relationship": "direct", "direction": "positive",
            "mechanism": "汽车补贴支持更新需求。", "evidence": [self.ref], "uncertainties": [],
        }

    def reply(self, stage, messages):
        payload = json.loads(messages[-1]["content"])
        paragraph_id, text = next(iter(payload["paragraphs"].items()))
        reference = {"doc_id": payload["doc_id"], "paragraph_id": paragraph_id, "quote": text[:8]}
        if stage == "extract":
            result = {
                "event_type": "consumption_support", "policy_objectives": [],
                "policy_tools": [{"text": "以旧换新", "evidence": [reference]}],
                "target_entities": [], "conditions": [], "uncertainties": [],
            }
        else:
            result = {"industry_hypotheses": [{**self.hyp, "evidence": [reference]}]}
        return Completion(json.dumps(result, ensure_ascii=False), "test", "model-test", "stop", {"total_tokens": 10}, 1)

    def analyze(self, case=None, complete=None, *, source="live"):
        return analyze_policy(
            self.store, case or self.case, complete or self.reply, source=source,
            provider="tests", model="model-test",
        )

    def test_industries_and_pdf_locations_follow_material_context(self):
        self.assertEqual(self.case.pages, {"P001": 2, "P002": 3})
        self.assertEqual(set(ImportedIndustryHypothesis.model_json_schema()["properties"]["industry_code"]["enum"]),
                         set(IMPORTED_INDUSTRIES))
        messages = build_messages("map", self.case, {})
        prompt = json.loads(messages[-1]["content"])
        self.assertEqual(prompt["industry_dictionary"], IMPORTED_INDUSTRIES)
        for code in IMPORTED_INDUSTRIES:
            data = {"industry_hypotheses": [{**self.hyp, "industry_code": code}]}
            validate_stage("map", json.dumps(data), self.case)
        with self.assertRaises(ValidationError):
            validate_stage("map", json.dumps({"industry_hypotheses": [{**self.hyp, "industry_code": "123456"}]}), self.case)
        with self.assertRaises(ValidationError):
            validate_stage("map", json.dumps({"industry_hypotheses": [self.hyp]}), replace(self.case, snapshot_id="v0"))

    def test_reviews_reload_and_only_confirmed_enter_handoff(self):
        result = self.analyze()
        analysis_id = result["analysis_id"]
        self.assertNotIn("snapshot_id", result)
        with self.assertRaisesRegex(ValueError, "尚无已确认"):
            reviewed_industry_handoff(result, self.case)
        review_hypothesis(self.store, self.case, analysis_id, "H001", "approved", "同学", "核对原文")
        review_hypothesis(
            self.store, self.case, analysis_id, "H001", "edited", "同学", "调整传导",
            {**self.hyp, "direction": "mixed"},
        )
        loaded = load_case_analysis(PolicyStore(self.store.path), self.case)
        self.assertEqual(loaded["hypotheses"][0]["effective"]["direction"], "mixed")
        self.assertEqual([row["action"] for row in loaded["reviews"]], ["approved", "edited"])
        handoff = reviewed_industry_handoff(loaded, self.case)
        self.assertEqual(handoff["industry_codes"], ["801880"])
        self.assertEqual(handoff["document_version"], "doc-a")
        self.assertEqual(handoff["review_ids"], [loaded["reviews"][-1]["review_id"]])
        latest = review_hypothesis(self.store, self.case, analysis_id, "H001", "rejected", "同学", "重新核验")
        with self.assertRaisesRegex(ValueError, "尚无已确认"):
            reviewed_industry_handoff(latest, self.case)
        with patch("src.services.research_workspace.run_active_study") as market:
            with self.assertRaises(ValueError):
                run_reviewed_study(self.store, self.case, analysis_id, ["801880"], self.root)
            market.assert_not_called()

    def test_unmatched_case_and_document_cannot_load_or_review(self):
        result = self.analyze()
        for switched in (replace(self.case, event_id="case-another"), replace(self.case, doc_id="doc-new")):
            self.assertIsNone(load_case_analysis(self.store, switched))
            with self.assertRaisesRegex(ValueError, "材料版本"):
                review_hypothesis(self.store, switched, result["analysis_id"], "H001", "approved", "同学", "核对原文")
        self.analyze(replace(self.case, doc_id="doc-new"))
        self.assertEqual(load_case_analysis(self.store, self.case)["analysis_id"], result["analysis_id"])

    def test_forged_quote_in_review_is_rejected_without_write(self):
        original = self.analyze()
        edited = {**self.hyp, "evidence": [{**self.ref, "quote": "找不到这段引文"}]}
        with self.assertRaisesRegex(ValueError, "未在对应段落找到"):
            review_hypothesis(self.store, self.case, original["analysis_id"], "H001", "edited", "同学", "验收", edited)
        self.assertEqual(self.store.read_analysis(original["analysis_id"])["reviews"], [])

    def test_chunked_document_has_all_stages_and_reuses_cache(self):
        case = replace(self.case, paragraphs={
            "P001": "支持汽车以旧换新。" * 6,
            "P002": "对符合条件的家用电器提供补贴。",
        })
        provider = Mock(side_effect=self.reply)
        with patch("src.services.policy_analysis.DOCUMENT_CHUNK_CHARS", 22):
            result = self.analyze(case, provider)
            self.assertGreater(result["chunk_count"], 2)
            self.assertEqual(len(result["stage_runs"]), len(set(result["stage_ids"])))
            seen = set()
            for args, _ in provider.call_args_list:
                payload = json.loads(args[1][-1]["content"])
                seen.update(payload["paragraphs"])
                self.assertLessEqual(sum(map(len, payload["paragraphs"].values())), 22)
            self.assertEqual(seen, {"P001", "P002"})
            self.assertEqual(len(result["extraction"]["policy_tools"]), 1)
            self.assertEqual(len(result["hypotheses"]), 1)
            blocked = Mock(side_effect=AssertionError("cached repeat unexpectedly used provider"))
            rerun = self.analyze(case, blocked)
            blocked.assert_not_called()
            self.assertEqual(rerun["analysis_id"], result["analysis_id"])

    def test_fixture_cannot_be_restored_as_live_or_handed_off(self):
        result = self.analyze(source="fixture")
        self.assertIsNone(load_case_analysis(self.store, self.case))
        result = review_hypothesis(self.store, self.case, result["analysis_id"], "H001", "approved", "同学", "验收")
        with self.assertRaisesRegex(ValueError, "仅用于验收"):
            reviewed_industry_handoff(result, self.case)
