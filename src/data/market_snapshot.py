"""Read verified M1 market data without requesting market data again."""

import csv
from dataclasses import dataclass
from datetime import date
from math import isfinite
from pathlib import Path

from config.settings import DEMO_INDUSTRIES, MARKET_BENCHMARK
from src.data.m1_snapshot import load_active_snapshot, verify_snapshot


@dataclass(frozen=True)
class MarketSnapshot:
    manifest: dict
    trading_dates: tuple[date, ...]
    prices: dict[str, dict[date, float]]


def read_active_market_snapshot() -> MarketSnapshot:
    folder, manifest = load_active_snapshot()
    return read_market_snapshot(folder, manifest)


def read_market_snapshot(folder: Path, manifest: dict) -> MarketSnapshot:
    verify_snapshot(folder, manifest)

    with (folder / "trade_calendar.csv").open(encoding="utf-8", newline="") as stream:
        calendar = [
            (date.fromisoformat(row["trade_date"]), int(row["relative_day"]))
            for row in csv.DictReader(stream)
        ]
    trading_dates = tuple(day for day, _ in calendar)
    event_date = date.fromisoformat(manifest["event_date"])
    if trading_dates != tuple(sorted(set(trading_dates))) or event_date not in trading_dates:
        raise ValueError("交易日历必须升序、唯一，并包含 M1 核定的事件日。")
    event_position = trading_dates.index(event_date)
    if any(offset != index - event_position for index, (_, offset) in enumerate(calendar)):
        raise ValueError("交易日历的相对日与 M1 事件日不一致。")

    names = {code: name for name, code in (*DEMO_INDUSTRIES, MARKET_BENCHMARK)}
    benchmark = MARKET_BENCHMARK[1]
    valid_dates = set(trading_dates)
    prices: dict[str, dict[date, float]] = {code: {} for code in names}
    with (folder / "market_daily.csv").open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            code = row["index_code"]
            day = date.fromisoformat(row["trade_date"])
            taxonomy = "CSI" if code == benchmark else "SW2021"
            if (
                row["snapshot_id"] != manifest["snapshot_id"]
                or code not in names
                or row["index_name"] != names[code]
                or row["taxonomy_version"] != taxonomy
            ):
                raise ValueError(f"{code} 行情代码、分类或快照版本不符。")
            if day not in valid_dates or day in prices[code]:
                raise ValueError(f"{code} 含非交易日或重复记录：{day}。")
            close = float(row["close"])
            if not isfinite(close) or close <= 0:
                raise ValueError(f"{code} {day} 收盘点位须为有限正数。")
            prices[code][day] = close

    return MarketSnapshot(manifest, trading_dates, prices)
