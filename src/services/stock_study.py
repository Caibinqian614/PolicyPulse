"""Archive and restore the stock data associated with an M8 result."""

from contextlib import closing
from datetime import date
import json
from pathlib import Path
import re
import sqlite3

from src.data.artifacts import persist_artifacts
from src.data.imported_market import read_archived_market
from src.data.m1_snapshot import json_bytes, sha256
from src.data.stock_market import SW_CLASS_SOURCES, STOCK_QUOTE_URL, collect_stock_market
from src.market.event_study import summarize_window
from src.market.stock_diagnostics import calculate_stock_diagnostics
from src.policy.schemas import IMPORTED_INDUSTRIES


SOURCE_VERSION = "sw2021-tencent-hfq-1"
_REPORT_BINDINGS = """
CREATE TABLE IF NOT EXISTS report_stock_baselines (
    run_id TEXT NOT NULL,
    industry_code TEXT NOT NULL,
    snapshot_id TEXT NOT NULL,
    PRIMARY KEY (run_id, industry_code)
)
"""


def _archive_path(root: Path, run_id: str, code: str) -> Path:
    if not re.fullmatch(r"m8-[0-9a-f]{16}", run_id) or code not in IMPORTED_INDUSTRIES:
        raise ValueError("个股快照需要有效的导入案例运行与行业代码。")
    return root / "stocks" / run_id / code


def _study_request(result: dict, code: str, daily: list[dict], root: Path) -> dict:
    inputs = result["inputs"]
    snapshot = read_archived_market(inputs["snapshot_id"], root)
    if (inputs["prices_sha256"] != snapshot.manifest["files"]["closes.json"]
            or inputs["calendar_sha256"] != sha256(json_bytes(snapshot.manifest["request"]["sessions"]))):
        raise ValueError("行业快照与原运行清单不符。")
    start, end = inputs["event_window"]
    calendar = snapshot.trading_dates
    event_index = calendar.index(date.fromisoformat(inputs["event_date"]))
    if event_index + start <= 0 or event_index + end >= len(calendar):
        raise ValueError("原行情快照缺少个股窗口需要的交易日。")
    sessions = [day.isoformat() for day in calendar[event_index + start - 1:event_index + end + 1]]
    if sessions[1:] != [row["trade_date"] for row in daily]:
        raise ValueError("个股交易日与原运行日表不符。")
    return {
        "run_id": result["run_id"], "industry_code": code, "event_date": inputs["event_date"],
        "market_snapshot_id": inputs["snapshot_id"], "sessions": sessions, "source_version": SOURCE_VERSION,
    }


def _read_archive(folder: Path, request: dict, daily: list[dict], start_at_event: bool = False) -> dict:
    content = (folder / "manifest.json").read_bytes()
    if folder.name != "stock-" + sha256(content)[:20]:
        raise ValueError("个股行情快照清单校验失败。")
    manifest = json.loads(content)
    if manifest["request"] != request:
        raise ValueError("个股行情快照与当前运行或交易日不符。")
    normalized = None
    for name, digest in manifest["files"].items():
        if not re.fullmatch(r"(?:industry_codes|stock_classifications)\.xls|(?:quotes|\d{6})\.json", name):
            raise ValueError("个股行情快照含无效文件名。")
        body = (folder / name).read_bytes()
        if sha256(body) != digest:
            raise ValueError(f"个股行情文件 {name} 校验失败。")
        if name == "quotes.json":
            normalized = json.loads(body)
    if normalized is None:
        raise ValueError("个股行情快照缺少规范化日线。")
    sessions = tuple(request["sessions"])
    quotes = normalized["quotes"]
    result = {
        "snapshot_id": folder.name,
        "classification_updated_through": normalized["classification_updated_through"],
        "sources": manifest["sources"],
        "quote_errors": normalized["quote_errors"],
        **calculate_stock_diagnostics(quotes, sessions, daily),
    }
    if start_at_event:
        start = next(index for index, row in enumerate(daily) if int(row["relative_day"]) == 0)
        main = daily[start:]
        returns = summarize_window(main)
        last = {**main[-1], "cumulative_benchmark_return": returns["benchmark"],
                "cumulative_actual_return": returns["actual"]}
        result["main"] = calculate_stock_diagnostics(quotes, sessions[start:], [*main[:-1], last])
    return result


def read_stock_study(
    result: dict, code: str, daily: list[dict], root: Path, *, start_at_event: bool = False,
    snapshot_id: str | None = None,
) -> dict | None:
    parent = _archive_path(root, result["run_id"], code)
    if snapshot_id is None:
        archives = [folder for folder in parent.glob("stock-*") if _stock_id(folder.name) and folder.is_dir()]
        if not archives:
            return None
        folder = max(archives, key=lambda item: (item.stat().st_mtime_ns, item.name))
    else:
        if not _stock_id(snapshot_id):
            raise ValueError("个股快照 ID 无效。")
        folder = parent / snapshot_id
    request = _study_request(result, code, daily, root)
    return _read_archive(folder, request, daily, start_at_event)


def _stock_id(value: str) -> bool:
    return re.fullmatch(r"stock-[0-9a-f]{20}", value) is not None


def list_stock_snapshot_ids(root: Path, run_id: str, code: str) -> list[str]:
    parent = _archive_path(root, run_id, code)
    return sorted(folder.name for folder in parent.glob("stock-*") if _stock_id(folder.name) and folder.is_dir())


def read_report_stock_study(
    result: dict, code: str, daily: list[dict], root: Path, *, snapshot_id: str | None = None,
) -> dict | None:
    if snapshot_id is not None:
        return read_stock_study(result, code, daily, root, start_at_event=True, snapshot_id=snapshot_id)

    run_id = result["run_id"]
    path = root / "report_stock_baselines.db"
    lookup = "SELECT snapshot_id FROM report_stock_baselines WHERE run_id=? AND industry_code=?"
    params = (run_id, code)
    if path.exists():
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(_REPORT_BINDINGS)
            row = db.execute(lookup, params).fetchone()
        if row:
            return read_stock_study(result, code, daily, root, start_at_event=True, snapshot_id=row[0])

    candidate = read_stock_study(result, code, daily, root, start_at_event=True)
    if candidate is None:
        return None
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(_REPORT_BINDINGS)
        db.execute(
            "INSERT INTO report_stock_baselines VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
            (*params, candidate["snapshot_id"]),
        )
        pinned = db.execute(lookup, params).fetchone()[0]
    if pinned == candidate["snapshot_id"]:
        return candidate
    return read_stock_study(result, code, daily, root, start_at_event=True, snapshot_id=pinned)


def run_stock_study(result: dict, code: str, daily: list[dict], root: Path) -> dict:
    parent = _archive_path(root, result["run_id"], code)
    request = _study_request(result, code, daily, root)
    normalized, raw = collect_stock_market(
        IMPORTED_INDUSTRIES[code], date.fromisoformat(request["event_date"]), tuple(request["sessions"]),
    )
    files = {**raw, "quotes.json": json_bytes(normalized)}
    manifest = {
        "request": request,
        "sources": {**SW_CLASS_SOURCES, "adjusted_stock_quotes": STOCK_QUOTE_URL},
        "files": {name: sha256(body) for name, body in files.items()},
    }
    content = json_bytes(manifest)
    folder = persist_artifacts(parent, "stock-" + sha256(content)[:20], {**files, "manifest.json": content})
    return _read_archive(folder, request, daily)
