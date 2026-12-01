"""Archive official historical closes and the exchange sessions used for M8."""

import json
import re
import ssl
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from math import isfinite
from pathlib import Path
from urllib.parse import urlencode

from config.settings import EVENT_WINDOW, MARKET_BENCHMARK
from src.data.artifacts import persist_artifacts
from src.data.m1_snapshot import json_bytes, sha256
from src.data.m1_sources import BENCHMARK_URL, SW_INTERMEDIATE_URL, SW_URL, fetch, source_prices, source_quote_rows
from src.data.market_snapshot import MarketSnapshot
from src.market.event_study import CHINA_TIME, run_industry_study, study_quality
from src.market.trading_calendar import CALENDAR_SOURCES, CALENDAR_VERSION
from src.policy.schemas import IMPORTED_INDUSTRIES


MARKET_ROOT = Path(__file__).resolve().parents[2] / "data" / "processed" / "v02_m8"
BENCHMARK = MARKET_BENCHMARK[1]
SOURCE_VERSION = "sws-csi-close-1"
SW_HISTORY_URL = "https://www.swsresearch.com/institute-sw/api/index_analysis/index_analysis_report/"


@dataclass(frozen=True)
class IndexBar:
    high: float | None
    low: float | None
    amount: float | None


def _optional_quote(value: object, *, allow_zero: bool = False) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not isfinite(number) or number < 0 or (number == 0 and not allow_zero):
        return None
    return number


def _normalize_closes(
    raw: bytes, code: str, calendar: tuple[date, ...],
) -> tuple[dict[str, float], int]:
    expected = set(calendar)
    prices: dict[str, float] = {}
    duplicates = 0
    for raw_day, raw_close in source_prices(raw, code, sw_codes=tuple(IMPORTED_INDUSTRIES)):
        day = date.fromisoformat(str(raw_day))
        if day < calendar[0] or day > calendar[-1]:
            continue
        if day not in expected:
            raise ValueError(f"{code} 在非交易日 {day} 返回收盘点位。")
        value = float(raw_close)
        if not isfinite(value) or value <= 0:
            raise ValueError(f"{code} {day} 的收盘点位无效。")
        key = day.isoformat()
        if key in prices:
            if prices[key] != value:
                raise ValueError(f"{code} {day} 存在互相冲突的收盘点位。")
            duplicates += 1
        prices[key] = value
    if not prices:
        raise ValueError(f"{code} 在所需日期内没有收盘点位。")
    return prices, duplicates


def _supplement_sw_closes(
    code: str, missing: set[date], context: ssl.SSLContext,
) -> tuple[dict[str, float], dict[str, bytes], dict[str, str]]:
    prices, files, sources = {}, {}, {}
    while missing:
        first = min(missing)
        batch = {day for day in missing if (day - first) < timedelta(days=45)}
        missing = missing - batch
        url = SW_HISTORY_URL + "?" + urlencode({
            "page": 1, "page_size": 50, "index_type": "一级行业", "start_date": first.isoformat(),
            "end_date": max(batch).isoformat(), "type": "DAY", "swindexcode": code,
        })
        try:
            raw = fetch(url, context, timeout=8, attempts=1)
            payload = json.loads(raw)
            rows = payload["data"]["results"]
            if str(payload["code"]) != "200" or not isinstance(rows, list):
                raise ValueError("申万历史报表响应无效。")
            recovered = {}
            for row in rows:
                if str(row["swindexcode"]) != code:
                    raise ValueError("申万历史报表返回了不同的指数代码。")
                day = datetime.fromisoformat(row["bargaindate"]).date()
                if day in batch:
                    value = _optional_quote(row["closeindex"])
                    day_key = day.isoformat()
                    if value is None or recovered.get(day_key, value) != value:
                        raise ValueError("申万历史报表包含无效或冲突的收盘点位。")
                    recovered[day_key] = value
        except (OSError, ValueError, TypeError, KeyError):
            continue
        if recovered:
            name = f"{code}-history-{first.isoformat()}.json"
            prices.update(recovered)
            files[name] = raw
            sources[name] = url
    return prices, files, sources


def _request_content(codes: list[str], calendar: tuple[date, ...], calendar_version: str) -> dict:
    return {
        "codes": sorted(codes),
        "calendar_version": calendar_version,
        "source_version": SOURCE_VERSION,
        "sessions": [day.isoformat() for day in calendar],
    }


def _read_snapshot(folder: Path, prefix: str) -> MarketSnapshot:
    content = (folder / "manifest.json").read_bytes()
    if folder.name != prefix + sha256(content)[:20]:
        raise ValueError("行情快照清单校验失败。")
    snapshot = json.loads(content)
    payloads = {}
    for name, digest in snapshot["files"].items():
        if "/" in name or "\\" in name:
            raise ValueError("行情快照含无效文件名。")
        body = (folder / name).read_bytes()
        if sha256(body) != digest:
            raise ValueError(f"行情快照文件 {name} 校验失败。")
        payloads[name] = body
    prices = json.loads(payloads["closes.json"])
    return MarketSnapshot(
        {**snapshot, "snapshot_id": folder.name},
        tuple(date.fromisoformat(item) for item in snapshot["request"]["sessions"]),
        {code: {date.fromisoformat(day): price for day, price in rows.items()} for code, rows in prices.items()},
    )


def read_archived_market(snapshot_id: str, root: Path = MARKET_ROOT) -> MarketSnapshot:
    if not re.fullmatch(r"m8-snapshot-[0-9a-f]{20}-[0-9a-f]{20}", snapshot_id):
        raise ValueError("行情快照 ID 无效。")
    folder = root / "snapshots" / snapshot_id
    return _read_snapshot(folder, snapshot_id.rsplit("-", 1)[0] + "-")


def read_archived_index_bars(snapshot: MarketSnapshot, code: str, root: Path = MARKET_ROOT) -> dict[date, IndexBar]:
    name = f"{code}.json"
    digest = snapshot.manifest["files"].get(name)
    if code not in snapshot.prices or digest is None:
        return {}
    body = (root / "snapshots" / snapshot.manifest["snapshot_id"] / name).read_bytes()
    if sha256(body) != digest:
        raise ValueError(f"行情快照文件 {name} 校验失败。")
    return parse_index_bars(snapshot, code, body)


def parse_index_bars(snapshot: MarketSnapshot, code: str, body: bytes) -> dict[date, IndexBar]:
    if code == BENCHMARK:
        day_field, high_field, low_field, amount_field = "tradeDate", "high", "low", "tradingValue"
    else:
        # The daily trend feed maps bargainsum to amount and bargainamount to volume.
        day_field, high_field, low_field, amount_field = "bargaindate", "maxindex", "minindex", "bargainsum"
    bars = {}
    for row in source_quote_rows(body, code, sw_codes=tuple(IMPORTED_INDUSTRIES)):
        day = date.fromisoformat(str(row[day_field]))
        if day not in snapshot.prices[code]:
            continue
        high, low = _optional_quote(row.get(high_field)), _optional_quote(row.get(low_field))
        close = snapshot.prices[code][day]
        if high is None or low is None or not low <= close <= high:
            high = low = None
        amount = _optional_quote(row.get(amount_field), allow_zero=True)
        if day in bars:
            previous = bars[day]
            if (previous.high, previous.low) != (high, low):
                high = low = None
            if previous.amount != amount:
                amount = None
        bars[day] = IndexBar(high, low, amount)
    return bars


def _cached_snapshots(root: Path, prefix: str, request: dict) -> Iterator[MarketSnapshot]:
    folders = sorted(root.glob(prefix + "*"), key=lambda item: (item.stat().st_mtime_ns, item.name), reverse=True)
    for folder in folders:
        try:
            snapshot = _read_snapshot(folder, prefix)
            if snapshot.manifest["request"] == request and BENCHMARK in snapshot.prices:
                yield snapshot
        except (OSError, ValueError, KeyError, TypeError):
            continue


def _market_quality(
    snapshot: MarketSnapshot, codes: list[str], event_date: date | None, event_window: tuple[int, int],
) -> tuple[int, ...]:
    if event_date is None:
        return (sum(len(series) for series in snapshot.prices.values()),)
    benchmark = snapshot.prices[BENCHMARK]
    return study_quality(
        run_industry_study(
            snapshot.trading_dates, event_date, snapshot.prices.get(code, {}), benchmark,
            event_window=event_window,
        )[0]
        for code in codes
    )


def load_or_fetch_market(
    codes: list[str], calendar: tuple[date, ...], root: Path = MARKET_ROOT, *, refresh: bool = False,
    calendar_version: str = CALENDAR_VERSION, event_date: date | None = None,
    event_window: tuple[int, int] = EVENT_WINDOW, on_fallback: Callable[[str], None] | None = None,
) -> MarketSnapshot:
    codes = sorted(set(codes))
    if not codes or not set(codes).issubset(IMPORTED_INDUSTRIES):
        raise ValueError("请从当前可用的申万一级行业中选择至少一个行业。")
    if not calendar or tuple(sorted(set(calendar))) != calendar:
        raise ValueError("行情窗口需要唯一且升序的交易日历。")

    request = _request_content(codes, calendar, calendar_version)
    prefix = f"m8-snapshot-{sha256(json_bytes(request))[:20]}-"
    snapshots = root / "snapshots"

    def rank(snapshot: MarketSnapshot) -> tuple[int, ...]:
        return _market_quality(snapshot, codes, event_date, event_window)

    previous = max(_cached_snapshots(snapshots, prefix, request), key=rank, default=None)
    if previous is not None and not refresh:
        return previous

    now = datetime.now(CHINA_TIME)
    if calendar[-1] > now.date() or (calendar[-1] == now.date() and now.time() < time(15)):
        raise ValueError(f"窗口截止 {calendar[-1]} 的日线尚未收盘。可查看已完成的较短窗口。")

    start, end = calendar[0], calendar[-1]
    urls = {
        code: SW_URL + "?" + urlencode({"swindexcode": code, "period": "DAY"})
        for code in codes
    }
    urls[BENCHMARK] = BENCHMARK_URL + "?" + urlencode({
        "indexCode": BENCHMARK, "startDate": start.strftime("%Y%m%d"), "endDate": end.strftime("%Y%m%d"),
    })

    # Some publisher responses omit the intermediate CA. Root and hostname trust still apply.
    context = ssl.create_default_context()
    context.verify_flags &= ~getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0)
    issuer_error = None
    raw_files = {}
    try:
        issuer = fetch(SW_INTERMEDIATE_URL)
        context.load_verify_locations(cadata=ssl.DER_cert_to_PEM_cert(issuer))
        raw_files["sw_intermediate.crt"] = issuer
    except (OSError, ValueError) as error:
        issuer_error = str(error)

    def fetch_series(code: str) -> tuple[str, bytes, dict[str, float], int, str | None]:
        if code != BENCHMARK and issuer_error:
            return code, b"", {}, 0, "申万行情证书链准备失败。"
        try:
            raw = fetch(urls[code], None if code == BENCHMARK else context)
            prices, duplicate_count = _normalize_closes(raw, code, calendar)
            return code, raw, prices, duplicate_count, None
        except (OSError, ValueError, TypeError, KeyError) as error:
            return code, b"", {}, 0, str(error)

    closes = {}
    coverage = {}
    source_errors = {}
    supplements = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for code, raw, prices, duplicate_count, error in pool.map(fetch_series, (*codes, BENCHMARK)):
            if error is not None:
                source_errors[code] = error
            else:
                raw_files[f"{code}.json"] = raw
                if code != BENCHMARK and len(prices) < len(calendar):
                    missing = {day for day in calendar if day.isoformat() not in prices}
                    recovered, files, sources = _supplement_sw_closes(code, missing, context)
                    if recovered:
                        prices.update(recovered)
                        raw_files.update(files)
                        supplements[code] = {"dates": sorted(recovered), "sources": sources}
            closes[code] = prices
            coverage[code] = {"observed": len(prices), "expected": len(calendar), "duplicates": duplicate_count}

    if BENCHMARK in source_errors:
        if previous is not None:
            if on_fallback:
                on_fallback("本次未能更新沪深 300 行情，已使用经校验的历史快照。")
            return previous
        raise ValueError(f"沪深 300 基准行情不可用。{source_errors[BENCHMARK]}")
    if all(code in source_errors for code in codes):
        if previous is not None:
            if on_fallback:
                on_fallback("本次未能更新所选行业行情，已使用经校验的历史快照。")
            return previous
        raise ValueError("所选行业的行情均不可用。" + " ".join(source_errors.values()))

    files = {**raw_files, "closes.json": json_bytes(closes)}
    manifest = {
        "request": request,
        "calendar_sources": {year: CALENDAR_SOURCES[year] for year in range(start.year, end.year + 1)},
        "quote_sources": urls,
        "coverage": coverage,
        "source_errors": source_errors,
        "files": {file: sha256(body) for file, body in files.items()},
    }
    if supplements:
        manifest["quote_supplements"] = supplements
    manifest_bytes = json_bytes(manifest)
    folder = persist_artifacts(snapshots, prefix + sha256(manifest_bytes)[:20], {**files, "manifest.json": manifest_bytes})
    fetched = _read_snapshot(folder, prefix)
    if previous is not None and rank(previous) > rank(fetched):
        if on_fallback:
            on_fallback("新取行情的可用性低于已有快照，已沿用可计算性更好的历史行情。")
        return previous
    return fetched
