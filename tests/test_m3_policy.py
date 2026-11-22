import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch

from pydantic import ValidationError

from src.data.policy_case import PolicyCase
from src.data.policy_store import PolicyStore
from src.policy.llm_client import ChatCompletionsClient, Completion, LLMConfig, LLMError
from src.policy.schemas import validate_stage
from src.services.policy_analysis import analyze_policy, review_hypothesis, reviewed_industry_handoff


def envelope(data: dict, model: str = "test-model") -> Completion:
    return Completion(json.dumps(data, ensure_ascii=False), "test-response", model, "stop", {}, 1)


class M3Tests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix=".m3-test-", dir=Path(__file__).resolve().parents[1])
        self.addCleanup(temporary.cleanup)
        self.db = Path(temporary.name) / "policy.db"
        self.store = PolicyStore(self.db)
        self.case = PolicyCase(
            "sample", "snapshot-one", "test", "doc", "https://example.test",
            {"P001": "银行净息差保持稳定。", "P002": "资产质押可获得流动性。"},
        )
        self.reference = {"doc_id": "doc", "paragraph_id": "P001", "quote": "净息差保持稳定"}
        self.extraction = {
            "event_type": "monetary_policy", "policy_objectives": [],
            "policy_tools": [{"text": "保持净息差稳定", "evidence": [self.reference]}],
            "target_entities": [], "conditions": [], "uncertainties": [],
        }
        self.candidate = {
            "industry_code": "801780", "relationship": "direct", "direction": "mixed",
            "mechanism": "银行净息差取决于资产及负债定价。", "evidence": [self.reference], "uncertainties": [],
        }

    def reply(self, stage, _messages):
        if stage == "extract":
            return envelope(self.extraction)
        return envelope({"industry_hypotheses": [self.candidate]})

    def analyze(self, reply=None, source="fixture", refresh=False):
        return analyze_policy(
            self.store, self.case, reply or self.reply, source=source,
            provider="test", model="test-model", endpoint="https://example.test", refresh=refresh,
        )

    def test_rejects_fabricated_mismatched_and_out_of_scope_evidence(self):
        for overrides in (
            {"quote": "并不存在的引文"},
            {"paragraph_id": "P002"},
            {"doc_id": "wrong"},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                candidate = deepcopy(self.candidate)
                candidate["evidence"][0].update(overrides)
                validate_stage("map", json.dumps({"industry_hypotheses": [candidate]}), self.case)

        for key, value in (("industry_code", "801180"), ("direction", "neutral"), ("relationship", "unknown")):
            with self.subTest(key=key), self.assertRaises(ValidationError):
                candidate = {**self.candidate, key: value}
                validate_stage("map", json.dumps({"industry_hypotheses": [candidate]}), self.case)

    def test_empty_mapping_is_valid_and_stray_fields_are_rejected(self):
        self.assertEqual(validate_stage("map", '{"industry_hypotheses":[]}', self.case),
                         {"industry_hypotheses": []})
        with self.assertRaises(ValidationError):
            validate_stage("extract", json.dumps({**self.extraction, "event_date": "2024-09-24"}), self.case)

    def test_duplicate_industry_mechanism_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "重复"):
            candidate = [self.candidate, self.candidate]
            validate_stage("map", json.dumps({"industry_hypotheses": candidate}), self.case)

    def test_invalid_json_is_retried_once_and_success_is_cached(self):
        reply = Mock(side_effect=[
            Completion("   ", None, "test-model", "stop", {}, 1),
            envelope(self.extraction),
            envelope({"industry_hypotheses": [self.candidate]}),
        ])
        result = self.analyze(reply)
        self.assertEqual([call.args[0] for call in reply.call_args_list], ["extract", "extract", "map"])
        self.assertIn("上次输出未通过校验", reply.call_args_list[1].args[1][-1]["content"])
        self.assertEqual(result["stage_runs"][0]["attempt"], 2)
        self.assertEqual(self.analyze(reply)["analysis_id"], result["analysis_id"])
        self.assertEqual(reply.call_count, 3)
        with self.store.connect() as database:
            self.assertEqual([row[0] for row in database.execute("SELECT status FROM llm_runs ORDER BY rowid")],
                             ["invalid", "succeeded", "succeeded"])

    def test_retry_budget_and_terminal_error(self):
        terminal = Mock(side_effect=LLMError("授权失败"))
        with self.assertRaises(RuntimeError):
            self.analyze(terminal)
        self.assertEqual(terminal.call_count, 1)
        retryable = Mock(side_effect=LLMError("会话超时", retryable=True))
        with self.assertRaises(RuntimeError):
            self.analyze(retryable)
        self.assertEqual(retryable.call_count, 2)

    def test_failed_mapping_reuses_successful_extraction(self):
        bad = Completion("{}", "bad-map", "test-model", "stop", {}, 1)
        reply = Mock(side_effect=[envelope(self.extraction), bad, bad])
        with self.assertRaisesRegex(RuntimeError, "map"):
            self.analyze(reply)
        good = Mock(side_effect=self.reply)
        result = self.analyze(good)
        self.assertEqual(result["hypotheses"][0]["review_status"], "pending")
        self.assertEqual([call.args[0] for call in good.call_args_list], ["map"])

    def test_fixture_reviews_preserve_edit_history_but_block_handoff(self):
        result = self.analyze()
        case_id = result["analysis_id"]
        with self.assertRaises(ValueError):
            self.store.read_analysis()
        edited = {**self.candidate, "direction": "unclear"}
        review_hypothesis(self.store, self.case, case_id, "H001", "approved", "测试者", "核对引文")
        review_hypothesis(self.store, self.case, case_id, "H001", "edited", "测试者", "细化方向", edited)
        revised = review_hypothesis(self.store, self.case, case_id, "H001", "rejected", "测试者", "证据不足")
        self.assertEqual(revised["hypotheses"][0]["candidate"]["direction"], "mixed")
        self.assertEqual(revised["hypotheses"][0]["effective"]["direction"], "unclear")
        self.assertEqual(revised["hypotheses"][0]["review_status"], "rejected")
        self.assertEqual([item["action"] for item in revised["reviews"]], ["approved", "edited", "rejected"])
        self.assertEqual(revised["reviews"][-1]["before"]["direction"], "unclear")
        with self.assertRaisesRegex(ValueError, "仅用于验收"):
            reviewed_industry_handoff(revised, self.case)

    def test_handoff_includes_only_confirmed_live_candidates(self):
        def reply(stage, messages):
            if stage == "extract":
                return self.reply(stage, messages)
            return envelope({"industry_hypotheses": [
                self.candidate, {**self.candidate, "industry_code": "801790"},
            ]})

        result = self.analyze(reply, source="live")
        with self.assertRaisesRegex(ValueError, "尚无已确认"):
            reviewed_industry_handoff(result, self.case)
        revised = review_hypothesis(
            self.store, self.case, result["analysis_id"], "H002", "approved", "测试者", "复核证据"
        )
        self.assertEqual(reviewed_industry_handoff(revised, self.case)["industry_codes"], ["801790"])
        self.assertEqual(PolicyStore(self.db).read_analysis()["analysis_id"], result["analysis_id"])

    def test_invalid_edit_leaves_no_review(self):
        result = self.analyze()
        changed = {**self.candidate, "evidence": [{**self.reference, "quote": "不存在的文本"}]}
        with self.assertRaises(ValueError):
            review_hypothesis(
                self.store, self.case, result["analysis_id"], "H001", "edited", "测试者", "改写", changed
            )
        self.assertEqual(self.store.read_analysis(result["analysis_id"])["reviews"], [])


class ChatCompletionsTests(unittest.TestCase):
    def setUp(self):
        self.config = LLMConfig("deepseek", "https://example.test/chat/completions", "test-model", "test-key")
        self.client = ChatCompletionsClient(self.config)

    @patch("src.policy.llm_client.requests.post")
    def test_json_protocol_and_usage_metadata(self, post):
        response = post.return_value
        response.status_code = 200
        response.json.return_value = {
            "id": "request-123", "model": "server-model",
            "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 32, "completion_tokens": 8, "total_tokens": 40},
        }
        result = self.client.complete("extract", [{"role": "user", "content": "JSON"}])
        self.assertEqual(result.request_id, "request-123")
        self.assertEqual(result.usage["total_tokens"], 40)
        self.assertEqual(post.call_args.kwargs["json"]["response_format"], {"type": "json_object"})
        self.assertEqual(post.call_args.kwargs["json"]["thinking"], {"type": "disabled"})
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer test-key")
        self.assertFalse(post.call_args.kwargs["allow_redirects"])
        self.assertNotIn("test-key", repr(self.config))

    @patch("src.policy.llm_client.requests.post")
    def test_status_controls_retry_without_showing_response_body(self, post):
        for status, retry in ((401, False), (429, True), (502, True), (400, False)):
            with self.subTest(status=status):
                post.return_value.status_code = status
                with self.assertRaises(LLMError) as outcome:
                    self.client.complete("map", [])
                self.assertEqual(outcome.exception.retryable, retry)
                post.return_value.json.assert_not_called()
