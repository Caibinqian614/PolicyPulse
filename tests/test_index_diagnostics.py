from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from src.data.imported_market import IndexBar, read_archived_index_bars
from src.data.m1_snapshot import json_bytes, sha256
from src.data.market_snapshot import MarketSnapshot
from src.market.index_diagnostics import calculate_index_diagnostics, segment_cars
from src.market.trading_calendar import required_trading_dates


class IndexDiagnosticsTests(unittest.TestCase):
    def test_segments_use_selected_window_and_preserve_missing_ar(self):
        daily = [{"relative_day": str(day), "abnormal_return": "0.01"} for day in range(-5, 6)]
        short = segment_cars(daily, (-1, 1))
        self.assertEqual([row["window"] for row in short], [(-1, -1), (0, 1), (2, 5)])
        self.assertEqual([row["car"] for row in short], [0.01, 0.02, None])
        self.assertEqual(short[-1]["status"], "outside_window")
        daily[-1]["abnormal_return"] = ""
        full = segment_cars(daily, (-5, 5))
        self.assertEqual([row["car"] for row in full], [0.05, 0.02, None])
        self.assertEqual(full[-1]["status"], "incomplete")

    def test_historical_windows_keep_gaps_and_ratios_use_independent_samples(self):
        day = date(2025, 1, 8)
        calendar = required_trading_dates(day, (-1, 1))
        event = calendar.index(day)
        symbol, benchmark = "801790", "000300"
        prices = {code: dict.fromkeys(calendar, 100.0) for code in (symbol, benchmark)}
        del prices[symbol][calendar[event - 100]]
        del prices[symbol][calendar[event - 40]]
        snapshot = MarketSnapshot({}, calendar, prices)
        inputs = {"benchmark_code": benchmark, "event_date": day.isoformat(),
                  "event_window": [-1, 1], "estimation_window": [-120, -21]}
        summary = {"index_code": symbol, "alpha": 0.0, "beta": 1.0, "car": 0.0}
        bars = dict.fromkeys(calendar, IndexBar(102, 98, 20))
        del bars[calendar[event - 40]]
        del bars[calendar[event - 30]]
        bars[day] = IndexBar(104, 96, 10)
        bars[calendar[event + 1]] = IndexBar(103, 97, 15)
        result = calculate_index_diagnostics(snapshot, inputs, summary, [], {symbol: bars, benchmark: {}})
        self.assertEqual(result["historical"], {"percentile": 1.0, "count": 90, "at_or_below": 90})
        ratios = result["ratios"][symbol]
        self.assertEqual((ratios["amount"]["ratio"], ratios["amount"]["count"]), (0.5, 58))
        self.assertEqual((ratios["amplitude"]["ratio"], ratios["amplitude"]["count"]), (2, 57))
        self.assertIsNone(result["ratios"][benchmark]["amount"]["ratio"])
        following = result["next_day_ratios"][symbol]
        self.assertEqual((following["amount"]["ratio"], following["amount"]["count"]), (0.75, 58))
        self.assertEqual((following["amplitude"]["ratio"], following["amplitude"]["count"]), (1.5, 57))

    def test_raw_fields_and_integrity(self):
        symbol, benchmark = "801790", "000300"
        day = date(2025, 1, 8)
        files = {
            f"{symbol}.json": json_bytes({"data": [{
                "swindexcode": symbol, "bargaindate": "20250108", "closeindex": 100,
                "maxindex": 103, "minindex": 97, "bargainamount": 42, "bargainsum": 700,
            }]}),
            f"{benchmark}.json": json_bytes({"data": [{
                "indexCode": benchmark, "indexNameCn": "沪深300", "tradeDate": "20250108", "close": 100,
                "high": 99, "low": 96, "tradingValue": 0,
            }]}),
        }
        snapshot = MarketSnapshot(
            {"snapshot_id": "fixture", "files": {name: sha256(body) for name, body in files.items()}},
            (day,), {symbol: {day: 100}, benchmark: {day: 100}},
        )
        with TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as directory:
            root = Path(directory)
            folder = root / "snapshots" / "fixture"
            folder.mkdir(parents=True)
            for name, body in files.items():
                (folder / name).write_bytes(body)
            self.assertEqual(read_archived_index_bars(snapshot, symbol, root), {day: IndexBar(103, 97, 700)})
            self.assertEqual(read_archived_index_bars(snapshot, benchmark, root), {day: IndexBar(None, None, 0)})
            (folder / f"{symbol}.json").write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "校验失败"):
                read_archived_index_bars(snapshot, symbol, root)
