"""Daily market-model event studies on an explicit A-share trading calendar."""

from bisect import bisect_left, bisect_right
from datetime import date, datetime, time, timedelta, timezone
from math import fsum, isfinite
from typing import Iterable, Mapping

import numpy as np
from statsmodels.regression.linear_model import OLS

from config.settings import ESTIMATION_WINDOW, EVENT_WINDOW


MODEL_VERSION = "market-model-ols-v1"
DATE_RULE_VERSION = "a-share-close-1500-v1"
MIN_OBSERVATIONS = 80
CAR_EPSILON = 0.001
CHINA_TIME = timezone(timedelta(hours=8))


def resolve_event_date(published_at: datetime, calendar: tuple[date, ...]) -> date:
    if published_at.utcoffset() is None:
        raise ValueError("公开时间需带时区。")
    local = published_at.astimezone(CHINA_TIME)
    day = local.date()
    if not calendar or not calendar[0] <= day <= calendar[-1]:
        raise ValueError("交易日历未覆盖公开日期。")
    if local.time() >= time(15, 0):
        index = bisect_right(calendar, day)
    else:
        index = bisect_left(calendar, day)
    if index == len(calendar):
        raise ValueError("交易日历缺少公开时点后的交易日。")
    return calendar[index]


def daily_returns(
    calendar: tuple[date, ...], prices: Mapping[date, float]
) -> dict[date, float | None]:
    returns: dict[date, float | None] = {calendar[0]: None} if calendar else {}
    for previous, current in zip(calendar, calendar[1:]):
        previous_close = prices.get(previous)
        current_close = prices.get(current)
        if previous_close is None or current_close is None:
            returns[current] = None
        else:
            value = current_close / previous_close - 1
            returns[current] = value if isfinite(value) else None
    return returns


def run_industry_study(
    calendar: tuple[date, ...],
    event_date: date,
    industry_closes: Mapping[date, float],
    benchmark_closes: Mapping[date, float],
    *, estimation_window: tuple[int, int] = ESTIMATION_WINDOW, event_window: tuple[int, int] = EVENT_WINDOW,
) -> tuple[dict, list[dict]]:
    event_position = calendar.index(event_date)
    estimation_start, estimation_end = estimation_window
    event_start, event_end = event_window
    if (
        event_position + min(estimation_start, event_start) - 1 < 0
        or event_position + max(estimation_end, event_end) >= len(calendar)
    ):
        raise ValueError("交易日历缺少计算窗口或窗口首日的前收盘交易日。")

    industry = daily_returns(calendar, industry_closes)
    market = daily_returns(calendar, benchmark_closes)
    estimation_dates = calendar[event_position + estimation_start:event_position + estimation_end + 1]
    pairs = []
    omitted_estimation_dates = []
    for day in estimation_dates:
        actual_return, market_return = industry[day], market[day]
        if actual_return is None or market_return is None:
            omitted_estimation_dates.append(day.isoformat())
        else:
            pairs.append((actual_return, market_return))

    alpha = beta = r_squared = None
    status = "complete"
    if len(pairs) < MIN_OBSERVATIONS:
        status = "insufficient_observations"
    else:
        target, benchmark = np.array(pairs, dtype=float).T
        design = np.column_stack((np.ones(len(benchmark)), benchmark))
        if np.linalg.matrix_rank(design) < 2:
            status = "rank_deficient"
        else:
            model = OLS(target, design, missing="raise", hasconst=True).fit()
            candidate_alpha, candidate_beta = map(float, model.params)
            if isfinite(candidate_alpha) and isfinite(candidate_beta):
                alpha, beta = candidate_alpha, candidate_beta
                if np.ptp(target) > 0 and isfinite(model.rsquared):
                    r_squared = float(model.rsquared)
            else:
                status = "nonfinite_fit"

    rows = []
    car = 0.0
    industry_growth = benchmark_growth = 1.0
    missing_event_dates = []
    for offset in range(event_start, event_end + 1):
        day = calendar[event_position + offset]
        actual_return, market_return = industry[day], market[day]
        expected_return = alpha + beta * market_return if alpha is not None and market_return is not None else None
        simple_excess = (
            actual_return - market_return if actual_return is not None and market_return is not None else None
        )
        ar = (
            actual_return - expected_return if actual_return is not None and expected_return is not None else None
        )
        if actual_return is None or market_return is None:
            missing_event_dates.append(day.isoformat())
        car = car + ar if car is not None and ar is not None else None
        industry_growth = _compound(industry_growth, actual_return)
        benchmark_growth = _compound(benchmark_growth, market_return)
        rows.append({
            "trade_date": day.isoformat(),
            "relative_day": offset,
            "industry_close": industry_closes.get(day),
            "benchmark_close": benchmark_closes.get(day),
            "actual_return": actual_return,
            "benchmark_return": market_return,
            "simple_excess_return": simple_excess,
            "expected_return": expected_return,
            "abnormal_return": ar,
            "car": car,
            "cumulative_actual_return": industry_growth - 1 if industry_growth is not None else None,
            "cumulative_benchmark_return": benchmark_growth - 1 if benchmark_growth is not None else None,
        })

    if status == "complete" and car is None:
        status = "incomplete_window"
    direction = None
    if status == "complete":
        if car > CAR_EPSILON:
            direction = "positive"
        elif car < -CAR_EPSILON:
            direction = "negative"
        else:
            direction = "near_zero"

    summary = {
        "status": status,
        "estimation_start": estimation_dates[0].isoformat(),
        "estimation_end": estimation_dates[-1].isoformat(),
        "nominal_observations": len(estimation_dates),
        "n_obs": len(pairs),
        "omitted_estimation_dates": omitted_estimation_dates,
        "missing_event_dates": missing_event_dates,
        "alpha": alpha,
        "beta": beta,
        "r_squared": r_squared,
        "car": car if status == "complete" else None,
        "observed_direction": direction,
    }
    return summary, rows


def _compound(growth: float | None, period_return: float | None) -> float | None:
    if growth is None or period_return is None:
        return None
    return growth * (1 + period_return)


def study_quality(summaries: Iterable[dict]) -> tuple[int, int, int]:
    """Rank studies by available CARs, event-day coverage and usable estimation pairs."""
    rows = list(summaries)
    return (
        sum(row["status"] == "complete" for row in rows),
        -sum(len(row["missing_event_dates"]) for row in rows),
        sum(row["n_obs"] for row in rows),
    )


def summarize_window(rows: list[dict]) -> dict:
    """Aggregate a contiguous window using unrounded daily results."""
    actual = benchmark = 1.0 if rows else None
    abnormal, excess = [], []
    for row in rows:
        sector = row["actual_return"]
        market = row["benchmark_return"]
        sector = float(sector) if sector not in (None, "") else None
        market = float(market) if market not in (None, "") else None
        actual = _compound(actual, sector)
        benchmark = _compound(benchmark, market)
        if row["abnormal_return"] not in (None, ""):
            abnormal.append(float(row["abnormal_return"]))
        if sector is not None and market is not None:
            excess.append(sector - market)
    return {
        "actual": actual - 1 if actual is not None else None,
        "benchmark": benchmark - 1 if benchmark is not None else None,
        "car": fsum(abnormal) if rows and len(abnormal) == len(rows) else None,
        "market_adjusted": fsum(excess) if rows and len(excess) == len(rows) else None,
    }
