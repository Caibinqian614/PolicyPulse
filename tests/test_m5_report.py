import copy
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn

from src.data.m1_snapshot import csv_bytes, sha256
from src.data.policy_case import PolicyCase
from src.report.presentation import METHOD_SOURCE
from src.report.research_report import build_research_report
from src.report.word_report import render_docx
from src.services.offline_demo import run_offline_demo


class ReportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix=".m5-test-", dir=Path(__file__).resolve().parents[1])
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name) / "run1"
        self.folder.mkdir()
        self.case = PolicyCase("event", "snapshot", "发布会测试", "doc", "https://example.test/policy", {})
        evidence = [{"paragraph_id": "P019", "quote": "测试原文", "doc_id": "doc"}]
        self.analysis = {
            "source": "live", "event_id": "event", "analysis_id": "analysis", "snapshot_id": "snapshot",
            "hypotheses": [{
                "hypothesis_id": "H001", "industry_name": "银行", "review_id": 7, "review_status": "approved",
                "effective": {
                    "industry_code": "801780", "direction": "mixed", "relationship": "direct",
                    "mechanism": "测试机制", "uncertainties": [], "evidence": evidence,
                },
            }],
            "reviews": [{"review_id": 7, "reviewer": "测试复核"}],
            "stage_runs": [{"requested_model": "test-model"}],
            "extraction": {"policy_tools": [{"text": "测试工具", "evidence": evidence}]},
        }
        self.manifest = {
            "snapshot_id": "snapshot", "event_date": "2024-09-24",
            "files": {"trade_calendar.csv": "calendar", "market_daily.csv": "market"},
            "time_evidence": {"schedule_url": "https://example.test/schedule"},
            "calendar_source": "https://example.test/calendar",
            "series": [
                {"index_code": "801780", "provider": "测试行情", "index_name": "银行"},
                {"index_code": "000300", "provider": "测试基准", "index_name": "沪深 300"},
            ],
            "sources": {
                "801780.json": {"url": "https://example.test/bank"},
                "000300.json": {"url": "https://example.test/benchmark"},
            },
        }
        fields = (
            "run_id", "snapshot_id", "event_id", "index_code", "relative_day", "trade_date",
            "actual_return", "benchmark_return", "expected_return", "abnormal_return", "car",
            "cumulative_actual_return",
        )
        rows = [
            ("run1", "snapshot", "event", "801780", -1, "2024-09-23", .01, .01, .01, 0, 0, .01),
            ("run1", "snapshot", "event", "801780", 0, "2024-09-24", .03, .02, .01, .02, .02, .0403),
            ("run1", "snapshot", "event", "801780", 1, "2024-09-25", .015, .01, .005, .01, .03, .0559045),
        ]
        body = csv_bytes(fields, rows)
        (self.folder / "daily_results.csv").write_bytes(body)
        self.result = {
            "run_id": "run1", "status": "complete", "daily_results_sha256": sha256(body),
            "inputs": {
                "industry_selection": "reviewed_policy", "policy_analysis_id": "analysis",
                "policy_review_ids": [7], "industry_codes": ["801780"], "snapshot_id": "snapshot",
                "event_id": "event", "event_date": "2024-09-24", "event_window": [-1, 1],
                "benchmark_code": "000300", "event_reference_at": "2024-09-24T09:10:58+08:00",
                "calendar_sha256": "calendar", "prices_sha256": "market", "algorithm_version": "market-model-ols-v1",
            },
            "industries": [{
                "index_code": "801780", "index_name": "银行", "status": "complete", "n_obs": 100,
                "alpha": .001, "beta": .6, "r_squared": .4, "car": .03,
                "estimation_start": "2024-03-28", "estimation_end": "2024-08-22",
            }],
        }

    def test_preview_and_word_tables_use_the_same_run_numbers(self):
        report = build_research_report(
            self.manifest, self.case, self.analysis, self.folder, self.result, sample=True
        )
        self.assertIn("+3.0000%", report.overview)
        document = Document(BytesIO(render_docx(report)))
        self.assertEqual(document.paragraphs[0].text, "发布会测试对银行的影响")
        self.assertEqual(document.paragraphs[0].style.name, "Title")
        for name in ("Title", "Subtitle", "Normal", "Heading 1", "Report Table", "Report Caption", "Header", "Footer"):
            fonts = document.styles[name].element.rPr.rFonts
            self.assertEqual(fonts.get(qn("w:eastAsia")), "SimSun")
            self.assertEqual(fonts.get(qn("w:ascii")), "Times New Roman")
            self.assertEqual(fonts.get(qn("w:hAnsi")), "Times New Roman")
            self.assertIsNone(fonts.get(qn("w:asciiTheme")))
        body = "\n".join(p.text for p in document.paragraphs)
        self.assertEqual(document.tables[0].cell(0, 0).text, "阶段和交易日")
        self.assertIn("主窗口 CAR 为 +3.0000%", body)
        self.assertIn("完整窗口 CAR +3.0000%", body)
        self.assertIn("贡献了约 67% 的主窗口异常收益", body)
        self.assertIn("测试机制", body)
        daily = next(table for table in document.tables if table.cell(0, 1).text == "交易日")
        headers = [cell.text for cell in daily.rows[0].cells]
        self.assertEqual(daily.cell(2, headers.index("AR")).text, "+2.0000%")
        self.assertIn("隔离验收样例", document.sections[0].header.paragraphs[0].text)
        self.assertIn("P019", "\n".join(paragraph.text for paragraph in document.paragraphs))
        urls = {link.target_ref for link in document.part.rels.values() if link.is_external}
        self.assertEqual(urls, {url for _, url in (*report.sources, METHOD_SOURCE)})

    def test_clean_offline_demo_exports_a_clearly_marked_report(self):
        _, result, report = run_offline_demo(["801780"], self.folder / "demo")
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["inputs"]["industry_selection"], "offline_demo")
        document = Document(BytesIO(render_docx(report)))
        text = "\n".join(paragraph.text for paragraph in document.paragraphs)
        self.assertIn("政策条款、行情和复核均为模拟样例", text)
        self.assertIn("隔离验收样例", document.sections[0].header.paragraphs[0].text)

    def test_old_reviews_and_demo_runs_cannot_export(self):
        stale = copy.deepcopy(self.analysis)
        stale["hypotheses"][0]["review_id"] = 8
        with self.assertRaisesRegex(ValueError, "复核"):
            build_research_report(self.manifest, self.case, stale, self.folder, self.result)
        demo = copy.deepcopy(self.result)
        demo["inputs"]["industry_selection"] = "v0_demo"
        with self.assertRaisesRegex(ValueError, "运行清单"):
            build_research_report(self.manifest, self.case, self.analysis, self.folder, demo)

    def test_conflicting_csv_summary_is_rejected(self):
        bad = copy.deepcopy(self.result)
        bad["industries"][0]["car"] = .02
        with self.assertRaisesRegex(ValueError, "汇总 CAR"):
            build_research_report(self.manifest, self.case, self.analysis, self.folder, bad)
