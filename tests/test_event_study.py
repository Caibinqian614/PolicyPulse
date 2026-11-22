import unittest
from datetime import date, datetime, timedelta

from src.market.event_study import daily_returns, resolve_event_date, run_industry_study


class EventDateTests(unittest.TestCase):
    calendar = tuple(date.fromisoformat(day) for day in ("2024-09-20", "2024-09-23", "2024-09-24"))

    def test_cutoff_and_nontrading_day(self):
        for timestamp, event_day in (
            ("2024-09-20T09:00:00+08:00", "2024-09-20"),
            ("2024-09-20T14:59:59+08:00", "2024-09-20"),
            ("2024-09-20T15:00:00+08:00", "2024-09-23"),
            ("2024-09-21T09:00:00+08:00", "2024-09-23"),
            ("2024-09-23T07:00:00+00:00", "2024-09-24"),
        ):
            with self.subTest(timestamp=timestamp):
                actual = resolve_event_date(datetime.fromisoformat(timestamp), self.calendar)
                self.assertEqual(actual.isoformat(), event_day)

    def test_requires_timezone_and_trading_day_coverage(self):
        for timestamp in ("2024-09-23T09:00:00", "2024-09-19T09:00:00+08:00", "2024-09-24T15:00:00+08:00"):
            with self.subTest(timestamp=timestamp), self.assertRaises(ValueError):
                resolve_event_date(datetime.fromisoformat(timestamp), self.calendar)


class DailyReturnTests(unittest.TestCase):
    def test_returns_use_immediately_preceding_trading_day(self):
        calendar = (date(2024, 9, 20), date(2024, 9, 23), date(2024, 9, 24))
        first, second, third = calendar
        complete = daily_returns(calendar, {first: 100, second: 110, third: 121})
        self.assertIsNone(complete[first])
        self.assertAlmostEqual(complete[second], 0.1)
        self.assertAlmostEqual(complete[third], 0.1)
        missing = daily_returns(calendar, {first: 100, third: 121})
        self.assertIsNone(missing[second])
        self.assertIsNone(missing[third])


class MarketModelTests(unittest.TestCase):
    def setUp(self):
        base = date(2024, 1, 1)
        self.calendar = tuple(
            day for offset in range(190) if (day := base + timedelta(days=offset)).weekday() < 5
        )
        self.event_position = 123
        self.event_date = self.calendar[self.event_position]
        self.benchmark = {self.calendar[0]: 100.0}
        self.industry = {self.calendar[0]: 100.0}
        self.shocks = {-1: 0.01, 0: -0.02, 1: 0.03}
        for index, day in enumerate(self.calendar[1:], 1):
            previous = self.calendar[index - 1]
            market_return = ((index % 11) - 5) * 0.001
            shock = self.shocks.get(index - self.event_position, 0)
            industry_return = 0.001 + 1.2 * market_return + shock
            self.benchmark[day] = self.benchmark[previous] * (1 + market_return)
            self.industry[day] = self.industry[previous] * (1 + industry_return)

    def test_ols_and_car_match_controlled_example(self):
        summary, rows = run_industry_study(self.calendar, self.event_date, self.industry, self.benchmark)
        self.assertEqual(summary["status"], "complete")
        self.assertEqual(summary["n_obs"], 100)
        self.assertAlmostEqual(summary["alpha"], 0.001, places=12)
        self.assertAlmostEqual(summary["beta"], 1.2, places=12)
        self.assertAlmostEqual(summary["r_squared"], 1.0, places=12)
        for row, expected_ar, expected_car in zip(rows, self.shocks.values(), (0.01, -0.01, 0.02)):
            self.assertAlmostEqual(row["abnormal_return"], expected_ar, places=12)
            self.assertAlmostEqual(row["car"], expected_car, places=12)
            self.assertAlmostEqual(
                row["simple_excess_return"], row["actual_return"] - row["benchmark_return"], places=12
            )
        left_close = self.industry[self.calendar[self.event_position - 2]]
        right_close = self.industry[self.calendar[self.event_position + 1]]
        self.assertAlmostEqual(rows[-1]["cumulative_actual_return"], right_close / left_close - 1, places=12)
        self.assertAlmostEqual(summary["car"], 0.02, places=12)

    def test_minimum_observation_boundary(self):
        for omitted, expected_status in ((20, "complete"), (21, "insufficient_observations")):
            with self.subTest(omitted=omitted):
                prices = self.industry.copy()
                first = self.event_position - 121
                for day in self.calendar[first:first + omitted]:
                    del prices[day]
                summary, _ = run_industry_study(self.calendar, self.event_date, prices, self.benchmark)
                self.assertEqual(summary["n_obs"], 100 - omitted)
                self.assertEqual(summary["status"], expected_status)
                if expected_status != "complete":
                    self.assertIsNone(summary["car"])

    def test_constant_benchmark_blocks_ols(self):
        flat_market = dict.fromkeys(self.calendar, 100.0)
        summary, rows = run_industry_study(self.calendar, self.event_date, self.industry, flat_market)
        self.assertEqual(summary["status"], "rank_deficient")
        self.assertIsNone(summary["beta"])
        self.assertTrue(all(row["abnormal_return"] is None for row in rows))

    def test_car_stays_missing_after_first_missing_ar(self):
        prices = self.industry.copy()
        del prices[self.calendar[self.event_position - 2]]
        summary, rows = run_industry_study(self.calendar, self.event_date, prices, self.benchmark)
        self.assertEqual(summary["status"], "incomplete_window")
        self.assertEqual(summary["missing_event_dates"], [self.calendar[self.event_position - 1].isoformat()])
        self.assertIsNone(rows[0]["abnormal_return"])
        self.assertIsNotNone(rows[-1]["abnormal_return"])
        self.assertTrue(all(row["car"] is None for row in rows))
        self.assertIsNone(summary["car"])
        self.assertIsNone(summary["observed_direction"])

    def test_required_previous_close_date_must_be_on_calendar(self):
        truncated = self.calendar[self.event_position - 120:]
        with self.assertRaisesRegex(ValueError, "前收盘"):
            run_industry_study(truncated, self.event_date, self.industry, self.benchmark)
