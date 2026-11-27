from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import xlrd

from src.data.stock_market import read_adjusted_closes, read_historical_members
from src.market.stock_diagnostics import calculate_stock_diagnostics
from src.services.stock_study import list_stock_snapshot_ids, read_report_stock_study, read_stock_study, run_stock_study


SESSIONS = ("2025-01-07", "2025-01-08", "2025-01-09")


def _study_rows():
    return [{"trade_date": day, "relative_day": str(i), "benchmark_return": "0.02", "actual_return": "",
             "cumulative_benchmark_return": "0.0404", "cumulative_actual_return": ""}
            for i, day in enumerate(SESSIONS[1:])]


class StockMetricsTests(unittest.TestCase):
    def test_membership_uses_latest_effective_class_before_filtering(self):
        def workbook(rows):
            sheet = Mock(nrows=len(rows))
            sheet.row_values.side_effect = rows.__getitem__
            return Mock(datemode=0, sheet_by_index=Mock(return_value=sheet))

        def serial(year, month, day):
            return xlrd.xldate.xldate_from_date_tuple((year, month, day), 0)

        last_year, event, tomorrow, revised = [serial(*parts) for parts in (
            (2024, 10, 1), (2025, 1, 8), (2025, 1, 9), (2025, 1, 10),
        )]
        dictionary = workbook([["行业代码", "一级行业名称"], ["490101", "非银金融"], ["480101", "银行"]])
        history = workbook([
            ["股票代码", "计入日期", "行业代码", "更新日期"],
            ["600030", last_year, "490101", last_year],
            ["600030", tomorrow, "480101", revised],
            ["600036", last_year, "490101", last_year],
            ["600036", event, "480101", revised],
        ])
        with patch("xlrd.open_workbook", side_effect=[dictionary, history]):
            members, published = read_historical_members(b"codes", b"history", "非银金融", date(2025, 1, 8))
        self.assertEqual((members, published), (["600030"], date(2025, 1, 10)))

    def test_quote_uses_requested_symbol_and_adjusted_series(self):
        payload = {"code": 0, "data": {"sh600030": {
            "qt": {"sh600030": ["1", "中信证券", "600030"]}, "day": [[SESSIONS[0], "1", "1"]],
            "hfqday": [[SESSIONS[1], "10", "11"], ["2024-01-01", "3", "4"]],
        }}}
        self.assertEqual(read_adjusted_closes(json.dumps(payload).encode(), "600030", SESSIONS),
                         {"name": "中信证券", "closes": {SESSIONS[1]: 11.0}})
        del payload["data"]["sh600030"]["hfqday"]
        self.assertEqual(read_adjusted_closes(json.dumps(payload).encode(), "600030", SESSIONS)["closes"], {})

    def test_missing_sessions_and_market_gaps_have_separate_denominators(self):
        closes = {
            "600030": {"name": "上涨", "closes": dict(zip(SESSIONS, (100, 101, 110)))},
            "601318": {"name": "持平", "closes": dict(zip(SESSIONS, (100, 100, 100)))},
            "601995": {"name": "窗口缺数", "closes": dict(zip(SESSIONS[1:], (100, 98)))},
        }
        result = calculate_stock_diagnostics(closes, SESSIONS, _study_rows())
        self.assertEqual([row["count"] for row in result["daily"]], [2, 3])
        self.assertEqual((result["total"], result["window"]["count"]), (3, 2))
        self.assertEqual((result["window"]["up"], result["window"]["down"], result["window"]["flat"]), (1, 0, 1))
        self.assertAlmostEqual(result["window"]["iqr"], 0.05)
        self.assertEqual(result["window"]["beat_market"], 1)
        self.assertIsNone(result["window"]["beat_industry"])
        self.assertIsNone(result["stocks"][-1]["window_return"])

    def test_archive_round_trip_is_offline_and_rejects_corrupted_data(self):
        result = {"run_id": "m8-0123456789abcdef"}
        request = {"sessions": list(SESSIONS), "event_date": SESSIONS[1]}
        normalized = {"classification_updated_through": "2025-01-10", "quote_errors": [],
                      "quotes": {"600030": {"name": "中信证券", "closes": dict.fromkeys(SESSIONS, 100)}}}
        with (
            TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as directory,
            patch("src.services.stock_study._study_request", return_value=request),
            patch("src.services.stock_study.collect_stock_market", return_value=(normalized, {})) as provider,
        ):
            root = Path(directory)
            self.assertIsNone(read_stock_study(result, "801790", _study_rows(), root))
            live = run_stock_study(result, "801790", _study_rows(), root)
            self.assertEqual(read_stock_study(result, "801790", _study_rows(), root), live)
            provider.assert_called_once()
            (root / "stocks" / result["run_id"] / "801790" / live["snapshot_id"] / "quotes.json").write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "校验失败"):
                read_stock_study(result, "801790", _study_rows(), root)

    def test_report_main_stock_window_recomputes_returns_and_coverage(self):
        result = {"run_id": "m8-0123456789abcdef"}
        sessions = (*SESSIONS, "2025-01-10")
        request = {"sessions": list(sessions), "event_date": sessions[2]}
        rows = [{"trade_date": day, "relative_day": str(i - 1), "benchmark_return": "0.02",
                 "actual_return": "0.01", "abnormal_return": "0",
                 "cumulative_benchmark_return": "0.061208", "cumulative_actual_return": "0.030301"}
                for i, day in enumerate(sessions[1:])]
        normalized = {
            "classification_updated_through": "2025-01-10", "quote_errors": [],
            "quotes": {
                "600030": {"name": "甲", "closes": dict(zip(sessions, (90, 100, 100, 100)))},
                "601318": {"name": "乙", "closes": dict(zip(sessions[1:], (100, 101, 103)))},
            },
        }
        with (
            TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as directory,
            patch("src.services.stock_study._study_request", return_value=request),
            patch("src.services.stock_study.collect_stock_market", return_value=(normalized, {})),
        ):
            root = Path(directory)
            run_stock_study(result, "801790", rows, root)
            report = read_stock_study(result, "801790", rows, root, start_at_event=True)
        self.assertEqual((report["window"]["count"], report["main"]["window"]["count"]), (1, 2))
        self.assertAlmostEqual(report["main"]["window"]["market_return"], .0404)
        self.assertEqual(report["main"]["window"]["beat_industry"], 1)

    def test_report_snapshot_stays_pinned_after_new_quotes_and_supports_explicit_history(self):
        result = {"run_id": "m8-0123456789abcdef"}
        request = {"sessions": list(SESSIONS), "event_date": SESSIONS[1]}
        rows = [dict(row, abnormal_return="0") for row in _study_rows()]
        normalized = {"classification_updated_through": "2025-01-10", "quote_errors": [],
                      "quotes": {"600030": {"name": "测试", "closes": dict.fromkeys(SESSIONS, 100)}}}
        with (
            TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as directory,
            patch("src.services.stock_study._study_request", return_value=request),
            patch("src.services.stock_study.collect_stock_market", return_value=(normalized, {})) as provider,
        ):
            root = Path(directory)
            self.assertIsNone(read_report_stock_study(result, "801790", rows, root))
            first = run_stock_study(result, "801790", rows, root)
            self.assertEqual(read_report_stock_study(result, "801790", rows, root)["snapshot_id"], first["snapshot_id"])
            normalized["quotes"]["600030"]["closes"][SESSIONS[-1]] = 110
            second = run_stock_study(result, "801790", rows, root)
            self.assertEqual(read_stock_study(result, "801790", rows, root)["snapshot_id"], second["snapshot_id"])
            pinned = read_report_stock_study(result, "801790", rows, root)
            switched = read_report_stock_study(result, "801790", rows, root, snapshot_id=second["snapshot_id"])
            self.assertEqual(pinned["window"]["up"], 0)
            self.assertEqual(switched["window"]["up"], 1)
            self.assertEqual(read_report_stock_study(result, "801790", rows, root), pinned)
            self.assertEqual(set(list_stock_snapshot_ids(root, result["run_id"], "801790")),
                             {first["snapshot_id"], second["snapshot_id"]})
            self.assertEqual(provider.call_count, 2)
