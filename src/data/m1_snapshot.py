"""Normalize, publish and verify the V0 M1 snapshot."""

import csv
import hashlib
import io
import json
import re
import tempfile
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from config.settings import CANDIDATE_EVENT_DATE, DEMO_CASE_TITLE, DEMO_INDUSTRIES, MARKET_BENCHMARK
from src.data.m1_sources import (
    HOLIDAYS_URL,
    TAXONOMY_URL,
    policy_evidence,
    retrieve_sources,
    source_prices,
    sw_taxonomy_matches,
    trading_dates,
)


EVENT_ID = "CN-FIN-20240924"
SCHEMA_VERSION = "v0-m1.1"
START_DATE = date(2024, 1, 1)
END_DATE = date(2024, 9, 25)
DATA_ROOT = Path(__file__).resolve().parents[2] / "data" / "processed" / "v0_m1"
CSV_FIELDS = ("snapshot_id", "index_code", "index_name", "taxonomy_version", "trade_date", "close")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def csv_bytes(fields: tuple[str, ...], rows: list[tuple]) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(fields)
    writer.writerows(rows)
    return output.getvalue().encode("utf-8")


def json_bytes(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def validate_prices(
    prices: list[tuple[str, object]], dates: list[date], code: str
) -> dict[date, Decimal]:
    closes = {}
    for label, raw_close in prices:
        day = date.fromisoformat(label)
        if not START_DATE <= day <= END_DATE:
            continue
        if day in closes:
            raise ValueError(f"{code} 出现重复交易日 {day}")
        try:
            close = Decimal(str(raw_close))
        except InvalidOperation as error:
            raise ValueError(f"{code} {day} 的收盘点位无效") from error
        if not close.is_finite() or close <= 0:
            raise ValueError(f"{code} {day} 的收盘点位无效")
        closes[day] = close

    expected = set(dates)
    missing = sorted(expected - closes.keys())
    unexpected = sorted(closes.keys() - expected)
    if missing or unexpected:
        raise ValueError(f"{code} 日历不匹配，缺失 {missing[:8]}，非交易日 {unexpected[:8]}")
    return closes


def build_snapshot(raw: dict[str, bytes], urls: dict[str, str]) -> tuple[dict, dict[str, bytes]]:
    paragraphs, evidence = policy_evidence(raw)
    dates = trading_dates(raw["holidays.html"], START_DATE, END_DATE)
    event_at = datetime.fromisoformat(evidence["announcement_marker_at"])
    event_day = event_at.date()
    if event_day != CANDIDATE_EVENT_DATE or event_day not in dates or event_at.time() >= time(15):
        raise ValueError("当前事件日结论仅适用已核实的 9 月 24 日发布会，请复核事件定义。")
    event_position = dates.index(event_day)
    if event_position < 121 or event_position + 1 >= len(dates):
        raise ValueError("日历缺少 T-121 或 T+1 所需覆盖。")
    required = dates[event_position - 121:event_position + 2]

    sources = {
        name: {"url": url, "sha256": sha256(raw[name]), "bytes": len(raw[name])}
        for name, url in urls.items()
    }
    fingerprint = sha256(json_bytes({"schema_version": SCHEMA_VERSION, "sources": sources}))
    snapshot_id = f"v0m1-{fingerprint[:16]}"
    series = []
    rows = []
    for name, code in (*DEMO_INDUSTRIES, MARKET_BENCHMARK):
        taxonomy = "CSI" if code == MARKET_BENCHMARK[1] else "SW2021"
        if taxonomy == "SW2021" and not sw_taxonomy_matches(raw["sw2021.md"], code, name):
            raise ValueError(f"分类资料未核对到 {name} {code} 为申万 2021 一级行业。")
        closes = validate_prices(source_prices(raw[f"{code}.json"], code), dates, code)
        rows.extend((snapshot_id, code, name, taxonomy, day.isoformat(), str(closes[day])) for day in dates)
        series.append({
            "index_code": code,
            "index_name": name,
            "taxonomy_version": taxonomy,
            "provider": "申万宏源研究" if taxonomy == "SW2021" else "中证指数",
            "rows": len(closes),
            "required_rows": len(required),
            "missing_required": 0,
            "duplicate_dates": 0,
        })

    files = {f"raw/{name}": content for name, content in raw.items()}
    files["policy_segments.csv"] = csv_bytes(
        ("doc_id", "paragraph_id", "text"),
        [(f"{EVENT_ID}-CSRC", f"P{n:03d}", p) for n, p in enumerate(paragraphs, 1)],
    )
    files["trade_calendar.csv"] = csv_bytes(
        ("trade_date", "relative_day"),
        [(day.isoformat(), index - event_position) for index, day in enumerate(dates)],
    )
    files["market_daily.csv"] = csv_bytes(CSV_FIELDS, rows)
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "snapshot_id": snapshot_id,
        "status": "validated",
        "prepared_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        "event_id": EVENT_ID,
        "event_title": DEMO_CASE_TITLE,
        "event_date": event_day.isoformat(),
        "time_confidence": "HIGH",
        "time_evidence": evidence,
        "policy_paragraphs": len(paragraphs),
        "calendar_source": HOLIDAYS_URL,
        "taxonomy_source": TAXONOMY_URL,
        "span_start": dates[0].isoformat(),
        "span_end": dates[-1].isoformat(),
        "required_start": required[0].isoformat(),
        "required_end": required[-1].isoformat(),
        "required_trading_days": len(required),
        "event_window_dates": [day.isoformat() for day in dates[event_position - 1:event_position + 2]],
        "series": series,
        "sources": sources,
        "files": {name: sha256(content) for name, content in files.items()},
    }
    return manifest, files


def _read_snapshot(root: Path, snapshot_id: str) -> tuple[Path, dict]:
    if not re.fullmatch(r"v0m1-[0-9a-f]{16}", snapshot_id):
        raise ValueError("无效的 M1 快照 ID。")
    folder = root / snapshot_id
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    if not (
        manifest["snapshot_id"] == snapshot_id
        and manifest["schema_version"] == SCHEMA_VERSION
        and manifest["status"] == "validated"
    ):
        raise ValueError("M1 快照清单的版本或状态无效。")
    return folder, manifest


def load_active_snapshot(root: Path = DATA_ROOT) -> tuple[Path, dict]:
    pointer = json.loads((root / "latest.json").read_text(encoding="utf-8"))
    return _read_snapshot(root, pointer["snapshot_id"])


def verify_snapshot(folder: Path, manifest: dict) -> None:
    expected_files = {
        "policy_segments.csv", "trade_calendar.csv", "market_daily.csv",
        *(f"raw/{name}" for name in manifest["sources"]),
    }
    if set(manifest["files"]) != expected_files:
        raise ValueError("M1 快照文件清单不完整。")
    for name in sorted(expected_files):
        if sha256((folder / name).read_bytes()) != manifest["files"][name]:
            raise ValueError(f"M1 快照文件校验失败：{name}")


def prepare_snapshot(root: Path = DATA_ROOT) -> tuple[Path, dict]:
    raw, urls = retrieve_sources(START_DATE, END_DATE)
    manifest, files = build_snapshot(raw, urls)
    root.mkdir(parents=True, exist_ok=True)
    snapshot_id = manifest["snapshot_id"]
    with tempfile.TemporaryDirectory(prefix=".prepare-", dir=root) as staging:
        stage = Path(staging)
        bundle = stage / "bundle"
        (bundle / "raw").mkdir(parents=True)
        for name, content in files.items():
            (bundle / name).write_bytes(content)
        (bundle / "manifest.json").write_bytes(json_bytes(manifest))
        target = root / snapshot_id
        try:
            bundle.rename(target)
        except OSError:
            if not target.is_dir():
                raise
        folder, manifest = _read_snapshot(root, snapshot_id)
        verify_snapshot(folder, manifest)
        pointer = stage / "latest.json"
        pointer.write_bytes(json_bytes({"snapshot_id": snapshot_id}))
        pointer.replace(root / "latest.json")
    return folder, manifest
