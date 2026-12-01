import json
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from src.data.artifacts import persist_artifacts
from src.data.imported_market import SW_HISTORY_URL, _normalize_closes, load_or_fetch_market
from src.data.market_snapshot import MarketSnapshot
from src.data.policy_case import PolicyCase
from src.market.trading_calendar import (
    CALENDAR_VERSION, LEGACY_CALENDAR_VERSION, event_date_bounds, publication_label, required_trading_dates,
    resolve_published_event,
)
from src.services.imported_study import find_imported_run, load_market_event, run_imported_study, save_market_event
from src.services.policy_analysis import reviewed_industry_handoff
from src.services.research_workspace import read_daily_rows


def _quote_rows(code, rows):
    if code == "000300":
        data = [{"indexCode": code, "indexNameCn": "沪深300", "tradeDate": day, "close": px} for day, px in rows]
    else:
        data = [{"swindexcode": code, "bargaindate": day, "closeindex": px} for day, px in rows]
    return json.dumps({"data": data}, ensure_ascii=False).encode("utf-8")


class TradingCalendarTests(unittest.TestCase):
    def test_close_boundary_holiday_and_weekend(self):
        scheduled = resolve_published_event("2024-09-30", "14:59:59", "time", "公开时标")
        self.assertEqual(scheduled["candidate_dates"], ["2024-09-30"])
        self.assertEqual(publication_label(scheduled), "盘中公开")
        after = resolve_published_event("2024-09-30", "15:00", "time", "公开时标")
        self.assertEqual(after["candidate_dates"], ["2024-10-08"])
        weekend = resolve_published_event("2025-01-04", "", "date", "发布于休市日")
        self.assertEqual((weekend["mode"], weekend["candidate_dates"]), ("standard", ["2025-01-06"]))
        noon = resolve_published_event("2025-01-08", "12:30", "time", "午间公告")
        self.assertEqual((publication_label(noon), noon["candidate_dates"]), ("午间公开", ["2025-01-08"]))

    def test_uncertain_date_retains_two_candidates_and_no_clock(self):
        event = resolve_published_event("2025-01-08", "", "date", "只有日期")
        self.assertEqual(event["candidate_dates"], ["2025-01-08", "2025-01-09"])
        self.assertEqual((event["mode"], event["published_at"]), ("descriptive", None))
        with self.assertRaises(ValueError):
            resolve_published_event("", "", "date", "")
        with self.assertRaisesRegex(ValueError, "超出"):
            resolve_published_event("2027-02-01", "", "date", "材料")
        with self.assertRaisesRegex(ValueError, "缺|不足"):
            required_trading_dates(date(2024, 1, 2), (-1, 1), LEGACY_CALENDAR_VERSION)

    def test_extended_history_and_explicit_window_bounds(self):
        event_day = date(2024, 3, 4)
        dates = required_trading_dates(event_day, (-1, 1))
        self.assertEqual((dates.index(event_day), len(dates)), (121, 123))
        self.assertEqual(dates[0].year, 2023)
        self.assertNotIn(date(2023, 9, 29), dates)
        self.assertNotIn(date(2023, 10, 6), dates)
        self.assertEqual(event_date_bounds((-5, 5))[1], date(2026, 12, 24))
        with self.assertRaisesRegex(ValueError, "2026-12-24"):
            required_trading_dates(date(2026, 12, 28), (-5, 5))
        self.assertEqual(
            required_trading_dates(date(2025, 1, 8), (-1, 1), LEGACY_CALENDAR_VERSION),
            required_trading_dates(date(2025, 1, 8), (-1, 1)),
        )

    def test_both_windows_include_previous_close(self):
        event_day = date(2025, 1, 8)
        core = required_trading_dates(event_day, (-1, 1))
        full = required_trading_dates(event_day, (-5, 5))
        self.assertEqual((len(core), len(full)), (123, 127))
        self.assertEqual(core.index(event_day), 121)
        self.assertEqual(core, full[:123])
        self.assertNotIn(date(2025, 1, 1), full)


class ImportedStudyTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix=".m8-test-", dir=Path(__file__).resolve().parents[1])
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.case = PolicyCase("case-a", None, "政策", "doc-a", "", {"P001": "措施"})
        self.event_day = date(2025, 1, 8)
        self.analysis = {
            **self.case.version_filters, "source": "live", "analysis_id": "m7-a", "stage_runs": [{"llm_run_id": "a"}],
            "hypotheses": [{"effective": {"industry_code": "801880"}, "review_status": "approved", "review_id": 14}],
        }

    def test_provider_duplicate_and_missing_sessions(self):
        days = (date(2025, 1, 2), date(2025, 1, 3), date(2025, 1, 6))
        raw = _quote_rows("801880", [("20250102", 100), ("20250102", 100), ("20250106", 104)])
        prices, duplicates = _normalize_closes(raw, "801880", days)
        self.assertEqual(duplicates, 1)
        self.assertNotIn("2025-01-03", prices)
        with self.assertRaisesRegex(ValueError, "冲突"):
            _normalize_closes(_quote_rows("801880", [("20250102", 100), ("20250102", 101)]), "801880", days)
        with self.assertRaisesRegex(ValueError, "非交易日"):
            _normalize_closes(_quote_rows("801880", [("20250104", 100)]), "801880", days)

    def test_official_snapshot_cache_and_partial_fetch(self):
        days = (date(2025, 1, 2), date(2025, 1, 3))
        rows = [("20250102", 100), ("20250103", 101)]

        def public_fetch(url, context=None):
            if url.endswith(".crt"):
                return b"issuer"
            if "indexCode=000300" in url:
                return _quote_rows("000300", rows)
            if "swindexcode=801110" in url:
                raise OSError("source unavailable")
            return _quote_rows("801880", rows)

        context = Mock(verify_flags=0)
        with (
            patch("src.data.imported_market.fetch", side_effect=public_fetch),
            patch("src.data.imported_market.ssl.create_default_context", return_value=context),
        ):
            data = load_or_fetch_market(["801880", "801110"], days, self.root)
        self.assertEqual(data.manifest["source_errors"], {"801110": "source unavailable"})
        self.assertEqual(data.prices["801110"], {})
        with patch("src.data.imported_market.fetch", side_effect=AssertionError("offline")) as fetch:
            cached = load_or_fetch_market(["801110", "801880"], days, self.root)
        self.assertEqual(data, cached)
        fetch.assert_not_called()

    def test_refresh_cannot_replace_calculable_window_with_more_but_incomplete_quotes(self):
        window = (-1, 1)
        calendar = required_trading_dates(self.event_day, window)
        quotes = {day.strftime("%Y%m%d"): 100 + i * .2 + i % 3 for i, day in enumerate(calendar)}
        gap_dates = [calendar[calendar.index(self.event_day) - offset].strftime("%Y%m%d") for offset in (20, 19, 18)]
        industry = {day: 2 * price for day, price in quotes.items() if day not in gap_dates}

        def public_fetch(url, context=None, **kwargs):
            if url.endswith(".crt"):
                return b"issuer"
            if "indexCode=000300" in url:
                return _quote_rows("000300", quotes.items())
            if url.startswith(SW_HISTORY_URL):
                raise OSError("historical report unavailable")
            return _quote_rows("801880", industry.items())

        args = dict(event_date=self.event_day, event_window=window)
        warning = Mock()
        with (
            patch("src.data.imported_market.fetch", side_effect=public_fetch),
            patch("src.data.imported_market.ssl.create_default_context", return_value=Mock(verify_flags=0)),
        ):
            older = load_or_fetch_market(["801880"], calendar, self.root, **args)
            # More total dates, but the missing T0 close blocks both T0 and T+1.
            industry.update({day: 2 * price for day, price in quotes.items()})
            del industry[self.event_day.strftime("%Y%m%d")]
            refreshed = load_or_fetch_market(
                ["801880"], calendar, self.root, refresh=True, on_fallback=warning, **args,
            )
        self.assertEqual(older, refreshed)
        self.assertEqual(len(list((self.root / "snapshots").glob("m8-snapshot-*"))), 2)
        warning.assert_called_once()
        with patch("src.data.imported_market.fetch", side_effect=AssertionError("offline")) as fetch:
            reused = load_or_fetch_market(["801880"], calendar, self.root, **args)
        self.assertEqual(reused, older)
        fetch.assert_not_called()

    def test_history_report_fills_only_missing_dates_and_archives_the_raw_source(self):
        days = (date(2025, 1, 2), date(2025, 1, 3), date(2025, 1, 6))
        code = "801880"
        trend = _quote_rows(code, [("20250102", 100), ("20250106", 104)])

        def public_fetch(url, context=None, **kwargs):
            if url.endswith(".crt"):
                return b"issuer"
            if "indexCode=000300" in url:
                return _quote_rows("000300", [("20250102", 200), ("20250103", 201), ("20250106", 202)])
            if url.startswith(SW_HISTORY_URL):
                self.assertIn("start_date=2025-01-03&end_date=2025-01-03", url)
                return report
            return trend

        row = {"swindexcode": code, "bargaindate": "2025-01-03T08:00:00+08:00", "closeindex": "101.5"}
        other_date = dict(row, bargaindate="2025-01-02", closeindex="500")
        report = json.dumps({"code": "200", "data": {"results": [row, other_date]}}).encode()
        with (
            patch("src.data.imported_market.fetch", side_effect=public_fetch),
            patch("src.data.imported_market.ssl.create_default_context", return_value=Mock(verify_flags=0)),
        ):
            improved = load_or_fetch_market([code], days, self.root)
            report = json.dumps({"code": "200", "data": {"results": [dict(row, swindexcode="801110")]}}).encode()
            selected = load_or_fetch_market([code], days, self.root, refresh=True)

        self.assertEqual(improved.prices[code], {days[0]: 100, days[1]: 101.5, days[2]: 104})
        self.assertEqual(improved.manifest["coverage"][code]["observed"], 3)
        supplement = improved.manifest["quote_supplements"][code]
        self.assertEqual(supplement["dates"], ["2025-01-03"])
        (name, url), = supplement["sources"].items()
        self.assertTrue(url.startswith(SW_HISTORY_URL))
        folder = self.root / "snapshots" / improved.manifest["snapshot_id"]
        self.assertEqual((folder / f"{code}.json").read_bytes(), trend)
        self.assertIn(b"101.5", (folder / name).read_bytes())
        self.assertEqual(selected, improved)

    def test_atomic_publication_recovers_from_transient_windows_denial(self):
        rename = Path.rename
        failed = False

        def first_denied(path, target):
            nonlocal failed
            if not failed:
                failed = True
                error = PermissionError("temporarily locked")
                error.winerror = 5
                raise error
            return rename(path, target)

        with patch.object(Path, "rename", first_denied), patch("src.data.artifacts.sleep") as sleep:
            folder = persist_artifacts(self.root, "checked", {"summary.json": b"{}"})
        self.assertEqual((folder / "summary.json").read_bytes(), b"{}")
        sleep.assert_called_once()

    def test_fit_binding_reuse_and_revision_invalidation(self):
        saved = save_market_event(self.case, "2025-01-08", "", "before_close", "上午官方介绍", self.root)
        again = save_market_event(self.case, "2025-01-08", "", "before_close", "上午官方介绍", self.root)
        self.assertEqual(saved, again)
        calendar = required_trading_dates(self.event_day, (-1, 1))
        market = {day: 100 + i * 0.2 + (i % 3) for i, day in enumerate(calendar)}
        prices = {"000300": market, "801880": {day: 2*value for day, value in market.items()}}
        data = MarketSnapshot(
            {
                "snapshot_id": "m8-snapshot-fixture", "request": {"sessions": [day.isoformat() for day in calendar]},
                "files": {"closes.json": "fixture"}, "calendar_sources": {}, "quote_sources": {},
                "coverage": {}, "source_errors": {},
            },
            calendar, prices,
        )
        output = self.root/"runs"
        with (
            patch("src.services.imported_study.load_case_analysis", return_value=self.analysis),
            patch("src.services.imported_study.load_or_fetch_market", return_value=data) as load,
        ):
            with self.assertRaisesRegex(ValueError, "已确认"):
                run_imported_study(Mock(), self.case, "2025-01-08", (-1, 1), ["801110"], self.root, output)
            load.assert_not_called()
            folder, result = run_imported_study(Mock(), self.case, "2025-01-08", (-1, 1), ["801880"], self.root, output)
        self.assertEqual(result["industries"][0]["n_obs"], 100)
        self.assertAlmostEqual(result["industries"][0]["car"], 0.0)
        self.assertEqual(result["inputs"]["policy_review_ids"], [14])
        self.assertEqual(result["inputs"]["calendar_version"], CALENDAR_VERSION)
        self.assertEqual(len(read_daily_rows(folder, result, "801880")), 3)
        handoff = reviewed_industry_handoff(self.analysis, self.case)
        self.assertEqual(find_imported_run(handoff, saved, "2025-01-08", (-1, 1), output), (folder, result))
        self.assertIsNone(find_imported_run({**handoff, "review_ids": [15]}, saved, "2025-01-08", (-1, 1), output))

        broken_prices = {day: price for day, price in prices["801880"].items() if day != self.event_day}
        broken = MarketSnapshot(
            {**data.manifest, "snapshot_id": "m8-snapshot-missing-event-close"},
            calendar, {**prices, "801880": broken_prices},
        )
        with (
            patch("src.services.imported_study.load_case_analysis", return_value=self.analysis),
            patch("src.services.imported_study.load_or_fetch_market", return_value=broken),
        ):
            _, blocked = run_imported_study(Mock(), self.case, "2025-01-08", (-1, 1), ["801880"], self.root, output)
        self.assertEqual(blocked["status"], "blocked")
        self.assertEqual(find_imported_run(handoff, saved, "2025-01-08", (-1, 1), output), (folder, result))

        new = save_market_event(self.case, "2025-01-08", "", "date", "仅知日期", self.root)
        self.assertNotEqual(new["event_revision"], saved["event_revision"])
        self.assertEqual(load_market_event(self.case, self.root), new)
        self.assertIsNone(find_imported_run(handoff, new, "2025-01-08", (-1, 1), output))
        self.assertTrue(folder.is_dir())
