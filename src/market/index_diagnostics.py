"""Supplement existing event-study runs with descriptive index indicators."""

from datetime import date
from math import fsum
from statistics import median

from src.data.imported_market import IndexBar
from src.data.market_snapshot import MarketSnapshot
from src.market.event_study import daily_returns


REFERENCE_OFFSETS = (-65, -6)
SEGMENTS = (("事件日前", -5, -1), ("事件日及次日", 0, 1), ("后续", 2, 5))


def segment_cars(daily: list[dict], window: tuple[int, int]) -> list[dict]:
    by_offset = {int(row["relative_day"]): row["abnormal_return"] for row in daily}
    segments = []
    for label, start, end in SEGMENTS:
        left, right = max(start, window[0]), min(end, window[1])
        if left > right:
            segments.append({"label": label, "window": (start, end), "car": None, "status": "outside_window"})
            continue
        values = [by_offset.get(day) for day in range(left, right + 1)]
        car = None if any(value in (None, "") for value in values) else fsum(float(value) for value in values)
        segments.append({"label": label, "window": (left, right), "car": car,
                         "status": "complete" if car is not None else "incomplete"})
    return segments


def historical_percentile(
    snapshot: MarketSnapshot, inputs: dict, summary: dict, window: tuple[int, int], car: float | None,
) -> dict:
    output = {"percentile": None, "count": 0, "at_or_below": 0}
    alpha, beta = (summary[key] for key in ("alpha", "beta"))
    if None in (alpha, beta, car):
        return output
    calendar = snapshot.trading_dates
    event_index = calendar.index(date.fromisoformat(inputs["event_date"]))
    actual = daily_returns(calendar, snapshot.prices[summary["index_code"]])
    market = daily_returns(calendar, snapshot.prices[inputs["benchmark_code"]])
    start, end = inputs["estimation_window"]
    dates = calendar[event_index + start:event_index + end + 1]
    residuals = [actual[day] - (alpha + beta * market[day])
                 if actual[day] is not None and market[day] is not None else None for day in dates]
    first, last = window
    width = last - first + 1
    totals = []
    for start_index in range(len(residuals) - width + 1):
        block = residuals[start_index:start_index + width]
        if None not in block:
            totals.append(fsum(block))
    if totals:
        count = sum(value <= car for value in totals)
        output = {"percentile": count / len(totals), "count": len(totals), "at_or_below": count}
    return output


def _ratio(current: float | None, history: list[float | None]) -> dict:
    valid = [value for value in history if value is not None]
    reference = median(valid) if valid else None
    return {"current": current, "median": reference, "count": len(valid),
            "ratio": current / reference if current is not None and reference else None}


def _day_ratios(
    snapshot: MarketSnapshot, code: str, bars: dict[date, IndexBar], event_index: int, offset: int,
) -> dict:
    calendar = snapshot.trading_dates
    prices = snapshot.prices[code]

    def values_at(index: int) -> tuple[float | None, float | None]:
        bar = bars.get(calendar[index])
        if bar is None:
            return None, None
        previous = prices.get(calendar[index - 1]) if index else None
        amplitude = (bar.high - bar.low) / previous if bar.high is not None and bar.low is not None and previous else None
        return bar.amount, amplitude

    start, end = REFERENCE_OFFSETS
    history = [values_at(index) for index in range(max(0, event_index + start), event_index + end + 1)]
    amount, amplitude = values_at(event_index + offset)
    return {"amount": _ratio(amount, [item[0] for item in history]),
            "amplitude": _ratio(amplitude, [item[1] for item in history])}


def calculate_index_diagnostics(
    snapshot: MarketSnapshot, inputs: dict, summary: dict, daily: list[dict], bars: dict[str, dict[date, IndexBar]],
) -> dict:
    event_index = snapshot.trading_dates.index(date.fromisoformat(inputs["event_date"]))
    next_day_covered = inputs["event_window"][1] >= 1 and event_index + 1 < len(snapshot.trading_dates)
    return {
        "segments": segment_cars(daily, tuple(inputs["event_window"])),
        "historical": historical_percentile(snapshot, inputs, summary, tuple(inputs["event_window"]), summary["car"]),
        "ratios": {code: _day_ratios(snapshot, code, series, event_index, 0) for code, series in bars.items()},
        "next_day_ratios": {
            code: _day_ratios(snapshot, code, series, event_index, 1) for code, series in bars.items()
        } if next_day_covered else {},
    }
