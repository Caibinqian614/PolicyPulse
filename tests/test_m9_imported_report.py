import json
from dataclasses import replace
from datetime import date
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from docx import Document

from src.data.imported_cases import ImportedCase
from src.data.m1_snapshot import sha256
from src.data.policy_case import imported_policy_input
from src.data.policy_import import PublicationClue, Segment
from src.data.policy_store import PolicyStore
from src.market.trading_calendar import required_trading_dates
from src.policy.llm_client import Completion
from src.report.imported_report import archive_imported_docx, build_imported_report
from src.report.presentation import APPENDIX
from src.report.research_report import IMPORTED_TEMPLATE_VERSION, format_percent
from src.report.word_report import render_docx
from src.services.imported_study import list_imported_runs, run_imported_study, save_market_event
from src.services.policy_analysis import analyze_policy, review_hypothesis


class ImportedReportsTests(unittest.TestCase):
    def setUp(self):
        stage = TemporaryDirectory(prefix=".m9-test-", dir=Path(__file__).resolve().parents[1])
        self.addCleanup(stage.cleanup)
        self.root = Path(stage.name)
        self.market = self.root / "market"
        self.output = self.root / "runs"
        self.store = PolicyStore(self.root / "policy.db")
        self.imported = ImportedCase(
            "case-example", "doc-example", "汽车置换补助", "pdf", "政策文件.pdf", "", "",
            (Segment("P001", "对符合条件的个人消费者给予汽车置换补助。", 2),),
            PublicationClue(), "2025-01-08", "", "date", "",
        )
        self.case = imported_policy_input(self.imported)
        quote = {"doc_id": self.case.doc_id, "paragraph_id": "P001", "quote": "给予汽车置换补助"}
        self.candidate = {
            "industry_code": "801880", "relationship": "direct", "direction": "positive",
            "mechanism": "补贴支持汽车置换需求。", "evidence": [quote], "uncertainties": [],
        }
        extract = {"event_type": "consumption_support", "policy_objectives": [],
                   "policy_tools": [{"text": "汽车置换补助", "evidence": [quote]}], "target_entities": [],
                   "conditions": [], "uncertainties": []}

        def model(stage, messages):
            payload = extract if stage == "extract" else {"industry_hypotheses": [self.candidate]}
            return Completion(json.dumps(payload, ensure_ascii=False), "request", "verified-model", "stop", {}, 1)

        original = analyze_policy(self.store, self.case, model, source="live", provider="test", model="verified-model")
        self.analysis_id = original["analysis_id"]
        approved = review_hypothesis(self.store, self.case, self.analysis_id, "H001", "approved", "测试者", "原文复核")
        self.approved_id = approved["reviews"][0]["review_id"]
        save_market_event(self.case, "2025-01-08", "", "before_close", "官方公开记录", self.market)
        self.folder, self.run = self.run_window((-1, 1))

    def run_window(self, window, reference="2025-01-08"):
        event_day = date.fromisoformat(reference)
        sessions = required_trading_dates(event_day, window)

        def fake_fetch(url, ssl_context=None):
            if url.endswith(".crt"):
                return b"local test issuer"
            base_prices = [100 + i * 0.15 + 0.7 * (i % 3) for i in range(len(sessions))]
            if "indexCode=000300" in url:
                rows = [{"indexCode": "000300", "indexNameCn": "沪深300", "tradeDate": day.isoformat(), "close": price}
                        for day, price in zip(sessions, base_prices)]
            else:
                rows = [{"swindexcode": "801880", "bargaindate": day.isoformat(),
                         "closeindex": 2 * price * (1.02 if day >= event_day else 1)}
                        for day, price in zip(sessions, base_prices)]
            return json.dumps({"data": rows}, ensure_ascii=False).encode()

        with (
            patch("src.data.imported_market.ssl.create_default_context", return_value=Mock(verify_flags=0)),
            patch("src.data.imported_market.fetch", side_effect=fake_fetch),
        ):
            return run_imported_study(
                self.store, self.case, reference, window, ["801880"], self.market, self.output,
            )

    def build(self, run=None, imported=None):
        run_id = (run or self.run)["run_id"]
        return build_imported_report(imported or self.imported, self.store, run_id, self.market, self.output)

    def test_report_uses_original_review_and_event_after_changes(self):
        review_hypothesis(self.store, self.case, self.analysis_id, "H001", "rejected", "测试者", "复审")
        save_market_event(self.case, "2025-01-08", "", "date", "后来只核实日期", self.market)
        report = self.build()
        self.assertEqual(report.inputs["policy_review_ids"], [self.approved_id])
        self.assertEqual(report.inputs["event_revision"], 1)
        self.assertEqual(report.hypotheses[0]["review_status"], "approved")
        self.assertEqual(report.event_window, ("2025-01-07", "2025-01-09"))
        self.assertTrue(report.outcomes[0]["direction_comparison"].startswith("一致"))
        self.assertEqual(len(list_imported_runs(self.case, self.output)), 1)

    def test_descriptive_report_and_actual_window_in_word(self):
        save_market_event(self.case, "2025-01-08", "", "date", "只能核定日期", self.market)
        _, run = self.run_window((-5, 5))
        report = self.build(run)
        self.assertTrue(report.descriptive)
        self.assertIn("参考交易日", report.scope)
        self.assertTrue(report.file_name.endswith("_m5_p5_report.docx"))
        doc = Document(BytesIO(render_docx(report)))
        body = "\n".join(p.text for p in doc.paragraphs)
        self.assertIn("描述性观察", body)
        self.assertIn("原文段号　P001", body)
        self.assertNotIn("第 2 页", body)
        self.assertIn("补贴支持汽车置换需求", body)
        self.assertIn("个股广度待核实", body)
        self.assertIn("主窗口 CAR 为 " + format_percent(report.outcomes[0]["main_window"]["car"]), body)
        appendix = next(p for p in doc.paragraphs if p.text == APPENDIX)
        self.assertTrue(appendix.paragraph_format.page_break_before)
        self.assertEqual(doc.paragraphs[0].text, "汽车置换补助对汽车的影响")
        daily = next(table for table in doc.tables if table.cell(0, 1).text == "交易日")
        self.assertEqual(len(daily.rows), 13)
        self.assertEqual(daily.cell(1, 0).text, "基期")
        self.assertEqual(daily.cell(2, 2).text, f"{float(report.daily_rows[0]['industry_close']):,.2f}")
        self.assertIn("候选参考日2025-01-09暂缺同口径对照", body)

    def test_descriptive_counterpart_uses_same_revision_only(self):
        save_market_event(self.case, "2025-01-08", "", "date", "只能核定日期", self.market)
        _, primary = self.run_window((-1, 1))
        self.assertEqual(self.build(primary).reference_runs, {})
        _, next_day = self.run_window((-1, 1), "2025-01-09")
        report = self.build(primary)
        self.assertEqual(report.reference_runs["2025-01-09"]["run_id"], next_day["run_id"])
        alternate = report.reference_runs["2025-01-09"]["industries"]["801880"]
        self.assertEqual(alternate["dates"], ("2025-01-09", "2025-01-10"))
        doc = Document(BytesIO(render_docx(report)))
        comparison = next(table for table in doc.tables if table.cell(0, 0).text == "候选参考日")
        self.assertEqual(comparison.cell(2, 1).text, "2025-01-09 至 2025-01-10")
        self.assertEqual(comparison.cell(2, 3).text, format_percent(alternate["market_adjusted"]))
        self.assertEqual(report.outcomes[0]["main_window"]["offsets"], (0, 1))

    def test_cross_case_and_damaged_daily_artifact_are_blocked(self):
        another = replace(self.imported, case_id="case-different")
        with self.assertRaisesRegex(ValueError, "原案例"):
            self.build(imported=another)
        self.assertEqual(list_imported_runs(imported_policy_input(another), self.output), [])
        day = self.folder / "daily_results.csv"
        day.write_bytes(day.read_bytes()+b"altered")
        with self.assertRaisesRegex(ValueError, "校验值"):
            self.build()

    def test_archived_snapshot_hash_is_verified(self):
        snapshot = self.market / "snapshots" / self.run["inputs"]["snapshot_id"] / "closes.json"
        snapshot.write_bytes(snapshot.read_bytes()+b" ")
        with self.assertRaisesRegex(ValueError, "校验失败"):
            self.build()

    def test_each_docx_export_leaves_its_own_verified_archive(self):
        report = self.build()
        root = self.root / "reports"
        downloaded = [archive_imported_docx(report, root), archive_imported_docx(report, root)]
        archives = sorted(root.iterdir())
        self.assertEqual(len(archives), 2)
        for folder in archives:
            meta = json.loads((folder/"manifest.json").read_bytes())
            body = (folder/meta["filename"]).read_bytes()
            self.assertEqual(meta["report_id"], folder.name)
            self.assertEqual(meta["run_id"], report.run_id)
            self.assertEqual(meta["report_industry_codes"], ["801880"])
            self.assertEqual(meta["template_version"], IMPORTED_TEMPLATE_VERSION)
            self.assertIn(meta["report_id"], "\n".join(p.text for p in Document(BytesIO(body)).paragraphs))
            self.assertEqual(meta["sha256"], sha256(body))
            self.assertIn(body, downloaded)

    def test_multi_industry_projection_exports_only_the_selected_review_and_market_rows(self):
        report = self.build()
        bank = {**report.outcomes[0], "index_code": "801780", "index_name": "银行"}
        bank_quote = {"doc_id": self.case.doc_id, "paragraph_id": "P002", "quote": "银行复核的条款"}
        bank_review = {**report.hypotheses[0], "industry_code": "801780", "review_id": 42, "evidence": [bank_quote]}
        mixed = replace(
            report, inputs={**report.inputs, "industry_codes": ["801880", "801780"],
                            "policy_review_ids": [self.approved_id, 42]},
            outcomes=[report.outcomes[0], bank], hypotheses=[report.hypotheses[0], bank_review],
            daily_rows=[*report.daily_rows, *({**day, "index_code": "801780"} for day in report.daily_rows)],
            sources=[*report.sources, ("申万宏源研究 · 银行（801780）", "https://example.test/bank")],
        )
        doc = Document(BytesIO(render_docx(mixed.for_industry("801780"))))
        titles = [p.text for p in doc.paragraphs if p.style.name == "Title"]
        self.assertEqual(titles, ["汽车置换补助对银行的影响"])
        self.assertEqual(doc.paragraphs[0].text, "汽车置换补助对银行的影响")
        body = "\n".join(p.text for p in doc.paragraphs)
        self.assertIn("人工复核　42", body)
        self.assertNotIn(f"人工复核　{self.approved_id}", body)
        self.assertEqual(len([table for table in doc.tables if table.cell(0, 1).text == "交易日"]), 1)
        selected = mixed.for_industry("801880")
        self.assertNotIn("https://example.test/bank", [url for _, url in selected.sources])
        self.assertTrue(selected.file_name.endswith("_801880_m1_p1_report.docx"))
