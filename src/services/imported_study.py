"""Run and restore event studies for reviewed imported cases."""

import json
import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import date
from importlib.metadata import version
from pathlib import Path

from config.settings import APP_VERSION, ESTIMATION_WINDOW
from src.data.imported_market import BENCHMARK, MARKET_ROOT, load_or_fetch_market, read_archived_index_bars, read_archived_market
from src.data.m1_snapshot import json_bytes, sha256
from src.data.policy_case import PolicyCase
from src.data.policy_store import PolicyStore, canonical_json, utc_now
from src.market.event_study import CAR_EPSILON, DATE_RULE_VERSION, MIN_OBSERVATIONS, MODEL_VERSION, study_quality
from src.market.index_diagnostics import calculate_index_diagnostics
from src.market.trading_calendar import CALENDARS, required_trading_dates, resolve_published_event
from src.policy.schemas import IMPORTED_INDUSTRIES
from src.services.event_study_run import export_study
from src.services.policy_analysis import reviewed_industry_handoff
from src.services.research_workspace import load_case_analysis


IMPORTED_EXPORT_ROOT = Path(__file__).resolve().parents[2] / "data" / "exports" / "v02_m8" / "runs"
_EVENT_SCHEMA = """
CREATE TABLE IF NOT EXISTS market_event_revisions (
    revision INTEGER PRIMARY KEY,
    case_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    payload TEXT NOT NULL,
    recorded_at TEXT NOT NULL
)
"""
_EVENT_CURRENT = """
SELECT revision, payload, recorded_at FROM market_event_revisions
WHERE case_id=? AND document_id=? ORDER BY revision DESC LIMIT 1
"""


def _event_view(row: tuple) -> dict:
    return {**json.loads(row[1]), "event_revision": row[0], "recorded_at": row[2]}


def load_market_event(
    case: PolicyCase, root: Path = MARKET_ROOT, *, revision: int | None = None,
) -> dict | None:
    path = root / "market_events.db"
    if not path.is_file():
        return None
    with closing(sqlite3.connect(path)) as db:
        if revision is None:
            row = db.execute(_EVENT_CURRENT, (case.event_id, case.doc_id)).fetchone()
        else:
            row = db.execute(
                "SELECT revision, payload, recorded_at FROM market_event_revisions "
                "WHERE case_id=? AND document_id=? AND revision=?",
                (case.event_id, case.doc_id, revision),
            ).fetchone()
    return _event_view(row) if row else None


def save_market_event(
    case: PolicyCase, day: str, clock: str, precision: str, evidence: str, root: Path = MARKET_ROOT,
) -> dict:
    if case.snapshot_id is not None:
        raise ValueError("当前入口用于已导入的政策案例。")
    event = resolve_published_event(day, clock, precision, evidence)
    payload = canonical_json(event)
    root.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(root / "market_events.db")) as db, db:
        db.execute(_EVENT_SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        current = db.execute(_EVENT_CURRENT, (case.event_id, case.doc_id)).fetchone()
        if current and current[1] == payload:
            return _event_view(current)
        now = utc_now()
        cursor = db.execute(
            "INSERT INTO market_event_revisions (case_id,document_id,payload,recorded_at) VALUES (?,?,?,?)",
            (case.event_id, case.doc_id, payload, now),
        )
        return {**event, "event_revision": cursor.lastrowid, "recorded_at": now}


def _selection(handoff: dict, event: dict, reference: str, window: tuple[int, int]) -> dict:
    return {
        "event_id": handoff["event_id"],
        "document_version": handoff["document_version"],
        "policy_analysis_id": handoff["analysis_id"],
        "policy_review_ids": handoff["review_ids"],
        "industry_codes": handoff["industry_codes"],
        "event_revision": event["event_revision"],
        "event_date": reference,
        "event_window": list(window),
        "analysis_mode": event["mode"],
        "calendar_version": event["calendar_version"],
        "event_date_rule": DATE_RULE_VERSION,
        "algorithm_version": MODEL_VERSION,
        "benchmark_code": BENCHMARK,
        "estimation_window": list(ESTIMATION_WINDOW),
    }


def run_imported_study(
    store: PolicyStore, case: PolicyCase, reference: str, window: tuple[int, int],
    codes: list[str], root: Path = MARKET_ROOT, output: Path = IMPORTED_EXPORT_ROOT,
    *, refresh: bool = False, on_market_fallback: Callable[[str], None] | None = None,
) -> tuple[Path, dict]:
    if case.snapshot_id is not None:
        raise ValueError("当前入口用于已导入的政策案例。")
    analysis = load_case_analysis(store, case)
    if analysis is None:
        raise ValueError("请先完成本案例的行业复核。")
    handoff = reviewed_industry_handoff(analysis, case, codes)
    event = load_market_event(case, root)
    if not event or event["calendar_version"] not in CALENDARS or reference not in event["candidate_dates"]:
        raise ValueError("请使用当前版本已核定的事件日。")
    calendar_version = event["calendar_version"]
    event_date = date.fromisoformat(reference)
    calendar = required_trading_dates(event_date, window, calendar_version)
    snapshot = load_or_fetch_market(
        handoff["industry_codes"], calendar, root, refresh=refresh, calendar_version=calendar_version,
        event_date=event_date, event_window=window, on_fallback=on_market_fallback,
    )
    manifest = snapshot.manifest
    inputs = {
        **_selection(handoff, event, reference, window),
        "app_version": APP_VERSION,
        "industry_selection": "reviewed_imported_policy",
        "policy_stage_ids": [row["llm_run_id"] for row in analysis["stage_runs"]],
        "event_reference_at": event["published_at"],
        "published_date": event["published_date"],
        "publication_precision": event["precision"],
        "publication_evidence": event["evidence"],
        "time_confidence": event["time_confidence"],
        "snapshot_id": manifest["snapshot_id"],
        "calendar_sha256": sha256(json_bytes(manifest["request"]["sessions"])),
        "prices_sha256": manifest["files"]["closes.json"],
        "calendar_sources": manifest["calendar_sources"],
        "quote_sources": manifest["quote_sources"],
        "coverage": manifest["coverage"],
        "source_errors": manifest["source_errors"],
        "minimum_observations": MIN_OBSERVATIONS,
        "car_epsilon": CAR_EPSILON,
        "versions": {name: version(name) for name in ("numpy", "statsmodels")},
    }
    if "quote_supplements" in manifest:
        inputs["quote_supplements"] = manifest["quote_supplements"]
    return export_study(inputs, snapshot.trading_dates, snapshot.prices, IMPORTED_INDUSTRIES, output, prefix="m8")


def _read_run(folder: Path) -> dict:
    result = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
    stored_id = f"m8-{sha256(json_bytes(result['inputs']))[:16]}"
    if stored_id != folder.name or stored_id != result["run_id"]:
        raise ValueError("量化运行清单校验失败。")
    return result


def load_index_diagnostics(inputs: dict, summary: dict, daily: list[dict], root: Path = MARKET_ROOT) -> dict:
    snapshot = read_archived_market(inputs["snapshot_id"], root)
    if (inputs["prices_sha256"] != snapshot.manifest["files"]["closes.json"]
            or inputs["calendar_sha256"] != sha256(json_bytes(snapshot.manifest["request"]["sessions"]))):
        raise ValueError("行情快照与本次运行不符。")
    codes = (summary["index_code"], inputs["benchmark_code"])
    bars = {code: read_archived_index_bars(snapshot, code, root) for code in codes}
    return calculate_index_diagnostics(snapshot, inputs, summary, daily, bars)


def _run_folders(output: Path) -> list[Path]:
    return sorted(output.glob("m8-*"), key=lambda item: (item.stat().st_mtime_ns, item.name), reverse=True)


def _belongs_to_case(result: dict, case: PolicyCase) -> bool:
    inputs = result["inputs"]
    return inputs.get("industry_selection") == "reviewed_imported_policy" and all(
        inputs.get(key) == value for key, value in case.version_filters.items()
    )


def list_imported_runs(case: PolicyCase, output: Path = IMPORTED_EXPORT_ROOT) -> list[dict]:
    runs = []
    for folder in _run_folders(output):
        try:
            result = _read_run(folder)
            if _belongs_to_case(result, case):
                runs.append(result)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return runs


def load_imported_run(
    case: PolicyCase, run_id: str, output: Path = IMPORTED_EXPORT_ROOT,
) -> tuple[Path, dict]:
    if not re.fullmatch(r"m8-[0-9a-f]{16}", run_id):
        raise ValueError("量化运行 ID 无效。")
    folder = output / run_id
    result = _read_run(folder)
    if not _belongs_to_case(result, case):
        raise ValueError("该运行需要对应原案例和政策材料。")
    return folder, result


def find_imported_run(
    handoff: dict, event: dict, reference: str, window: tuple[int, int], output: Path = IMPORTED_EXPORT_ROOT,
) -> tuple[Path, dict] | None:
    fields = _selection(handoff, event, reference, window)
    selected = None
    best_quality = None
    for folder in _run_folders(output):
        try:
            result = _read_run(folder)
            if all(result["inputs"].get(key) == value for key, value in fields.items()):
                quality = study_quality(result["industries"])
                if best_quality is None or quality > best_quality:
                    selected, best_quality = (folder, result), quality
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return selected
