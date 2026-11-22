"""Run V0 M2 against the active M1 snapshot and retain versioned result files."""

from datetime import date, datetime
from importlib.metadata import version
from pathlib import Path

from config.settings import APP_VERSION, DEMO_INDUSTRIES, ESTIMATION_WINDOW, EVENT_WINDOW, MARKET_BENCHMARK
from src.data.artifacts import persist_artifacts
from src.data.m1_snapshot import csv_bytes, json_bytes, sha256
from src.data.market_snapshot import read_active_market_snapshot
from src.market.event_study import (
    CAR_EPSILON,
    DATE_RULE_VERSION,
    MIN_OBSERVATIONS,
    MODEL_VERSION,
    resolve_event_date,
    run_industry_study,
)


EXPORT_ROOT = Path(__file__).resolve().parents[2] / "data" / "exports" / "v0_m2"
INDUSTRIES = {code: name for name, code in DEMO_INDUSTRIES}
DAILY_FIELDS = (
    "run_id", "snapshot_id", "event_id", "index_code", "trade_date", "relative_day",
    "industry_close", "benchmark_close", "actual_return", "benchmark_return",
    "simple_excess_return", "expected_return", "abnormal_return", "car",
    "cumulative_actual_return", "cumulative_benchmark_return",
)


def run_active_study(
    industry_codes: list[str] | None = None, output_root: Path = EXPORT_ROOT, *, reviewed_handoff: dict | None = None
) -> tuple[Path, dict]:
    selected = sorted(set(industry_codes) if industry_codes is not None else INDUSTRIES)
    if not selected or not set(selected).issubset(INDUSTRIES):
        raise ValueError("V0 M2 的行业限定为申万银行 801780 和非银金融 801790。")

    data = read_active_market_snapshot()
    manifest = data.manifest
    published_at = datetime.fromisoformat(manifest["time_evidence"]["announcement_marker_at"])
    event_date = resolve_event_date(published_at, data.trading_dates)
    if event_date != date.fromisoformat(manifest["event_date"]):
        raise ValueError("根据公开时点解析的事件日与 M1 已核验的事件日不一致。")

    benchmark_code = MARKET_BENCHMARK[1]
    inputs = {
        "app_version": APP_VERSION,
        "algorithm_version": MODEL_VERSION,
        "event_date_rule": DATE_RULE_VERSION,
        "event_id": manifest["event_id"],
        "event_date": event_date.isoformat(),
        "event_reference_at": published_at.isoformat(),
        "time_confidence": manifest["time_confidence"],
        "snapshot_id": manifest["snapshot_id"],
        "calendar_sha256": manifest["files"]["trade_calendar.csv"],
        "prices_sha256": manifest["files"]["market_daily.csv"],
        "benchmark_code": benchmark_code,
        "industry_codes": selected,
        "industry_selection": "v0_demo",
        "estimation_window": list(ESTIMATION_WINDOW),
        "event_window": list(EVENT_WINDOW),
        "minimum_observations": MIN_OBSERVATIONS,
        "car_epsilon": CAR_EPSILON,
        "versions": {name: version(name) for name in ("numpy", "statsmodels")},
    }
    if reviewed_handoff is not None:
        if (
            reviewed_handoff["event_id"] != inputs["event_id"]
            or reviewed_handoff["snapshot_id"] != inputs["snapshot_id"]
            or selected != reviewed_handoff["industry_codes"]
            or not reviewed_handoff["review_ids"]
        ):
            raise ValueError("行业复核记录与本次量化输入不一致。")
        inputs.update(
            industry_selection="reviewed_policy",
            policy_analysis_id=reviewed_handoff["analysis_id"],
            policy_review_ids=reviewed_handoff["review_ids"],
        )
    return export_study(inputs, data.trading_dates, data.prices, INDUSTRIES, output_root, prefix="v0m2")


def export_study(
    inputs: dict, trading_dates: tuple[date, ...], prices: dict[str, dict[date, float]],
    industry_names: dict[str, str], output_root: Path, *, prefix: str,
) -> tuple[Path, dict]:
    selected = inputs["industry_codes"]
    benchmark_code = inputs["benchmark_code"]
    event_date = date.fromisoformat(inputs["event_date"])
    run_id = f"{prefix}-{sha256(json_bytes(inputs))[:16]}"
    summaries = []
    daily = []
    for code in selected:
        summary, daily_rows = run_industry_study(
            trading_dates, event_date, prices.get(code, {}), prices[benchmark_code],
            estimation_window=tuple(inputs["estimation_window"]), event_window=tuple(inputs["event_window"]),
        )
        summaries.append({"index_code": code, "index_name": industry_names[code], **summary})
        for row in daily_rows:
            daily.append({
                "run_id": run_id,
                "snapshot_id": inputs["snapshot_id"],
                "event_id": inputs["event_id"],
                "index_code": code,
                **row,
            })

    complete = sum(summary["status"] == "complete" for summary in summaries)
    if complete == len(summaries):
        status = "complete"
    elif complete:
        status = "partial"
    else:
        status = "blocked"

    daily_csv = csv_bytes(DAILY_FIELDS, [tuple(row[field] for field in DAILY_FIELDS) for row in daily])
    result = {
        "run_id": run_id,
        "status": status,
        "inputs": inputs,
        "industries": summaries,
        "daily_results_sha256": sha256(daily_csv),
    }
    folder = persist_artifacts(output_root, run_id, {
        "summary.json": json_bytes(result),
        "daily_results.csv": daily_csv,
    })
    return folder, result
