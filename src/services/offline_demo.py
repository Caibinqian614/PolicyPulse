"""Generate a distributable demo from synthetic policy material and prices."""

from dataclasses import replace
from datetime import date
from importlib.metadata import version
from math import cos, sin
from pathlib import Path

from config.settings import APP_VERSION, DEMO_INDUSTRIES, ESTIMATION_WINDOW, EVENT_WINDOW, MARKET_BENCHMARK
from src.data.m1_snapshot import json_bytes, sha256
from src.data.policy_case import PolicyCase
from src.market.event_study import CAR_EPSILON, DATE_RULE_VERSION, MIN_OBSERVATIONS, MODEL_VERSION
from src.market.trading_calendar import required_trading_dates
from src.report.research_report import ResearchReport, assemble_report
from src.services.event_study_run import INDUSTRIES, export_study


DEMO_ROOT = Path(__file__).resolve().parents[2] / "data" / "exports" / "offline_demo"
DEMO_DATE = date(2024, 9, 24)
CASE = PolicyCase(
    "offline-demo-policy-1", "offline-demo-v1", "金融支持工具模拟政策", "offline-demo-material-1", "",
    {
        "P001": "示例政策拟对符合条件的小微企业新增贷款给予部分利息补贴，由参与银行核验贷款用途和申请资格。",
        "P002": "示例政策拟支持符合条件的融资租赁项目，通过公开申报确定资助范围，具体标准由实施办法规定。",
    },
    coverage_note="内置演示材料。政策条款、行情和复核均为模拟样例。",
)
MECHANISMS = {
    "801780": "贷款贴息可能降低借款成本并带动有效信贷需求，兑现取决于资格与预算。",
    "801790": "设备融资租赁支持可能带动符合资格的租赁业务，影响取决于执行范围。",
}


def demo_candidate(code: str) -> dict:
    paragraph = "P001" if code == "801780" else "P002"
    return {
        "industry_code": code, "direction": "positive", "relationship": "direct",
        "mechanism": MECHANISMS[code], "uncertainties": ["实际实施范围与规模待核实"],
        "evidence": [{"doc_id": CASE.doc_id, "paragraph_id": paragraph, "quote": CASE.paragraphs[paragraph]}],
    }


def run_offline_demo(codes: list[str], root: Path = DEMO_ROOT) -> tuple[Path, dict, ResearchReport]:
    calendar = required_trading_dates(DEMO_DATE, EVENT_WINDOW)
    codes = sorted(set(codes))
    if not codes or not set(codes) <= set(INDUSTRIES):
        raise ValueError("请选择至少一个模拟行业。")

    benchmark = MARKET_BENCHMARK[1]
    prices = {code: {} for code in (benchmark, *INDUSTRIES)}
    closes = dict.fromkeys(prices, 1000.0)
    event_position = calendar.index(DEMO_DATE)
    for index, day in enumerate(calendar):
        base_return = .006 * sin(index * .37) + .002 * cos(index * .19)
        for code, sensitivity, shock in ((benchmark, 1, 0), ("801780", .9, .021), ("801790", 1.15, .010)):
            residual = .001 * cos(index * .53) if code != benchmark else 0
            closes[code] *= 1 + sensitivity * base_return + residual + (shock if index == event_position else 0)
            prices[code][day] = closes[code]
    review_ids = {code: list(INDUSTRIES).index(code) + 1 for code in codes}
    inputs = {
        "app_version": APP_VERSION, "event_id": CASE.event_id, "snapshot_id": CASE.snapshot_id,
        "policy_analysis_id": "offline-demo-analysis", "policy_review_ids": list(review_ids.values()),
        "industry_selection": "offline_demo", "industry_codes": codes, "benchmark_code": benchmark,
        "event_date": DEMO_DATE.isoformat(), "event_reference_at": "2024-09-24T09:10:58+08:00",
        "estimation_window": list(ESTIMATION_WINDOW), "event_window": list(EVENT_WINDOW),
        "algorithm_version": MODEL_VERSION, "event_date_rule": DATE_RULE_VERSION,
        "minimum_observations": MIN_OBSERVATIONS, "car_epsilon": CAR_EPSILON,
        "prices_sha256": sha256(json_bytes({code: {day.isoformat(): value for day, value in values.items()}
                                          for code, values in prices.items()})),
        "versions": {name: version(name) for name in ("numpy", "statsmodels")},
    }
    names = {name_code: f"{name}（模拟）" for name, name_code in DEMO_INDUSTRIES}
    folder, result = export_study(inputs, calendar, prices, names, root / "runs", prefix="offline-demo")
    analysis = {
        "extraction": {"policy_tools": []},
        "stage_runs": [{"requested_model": "内置示例"}],
        "reviews": [{"review_id": review_id, "reviewer": "演示复核"} for review_id in review_ids.values()],
        "hypotheses": [{
            "effective": demo_candidate(code), "hypothesis_id": f"H{review_id:03d}", "industry_name": names[code],
            "review_id": review_id, "review_status": "approved",
        } for code, review_id in review_ids.items()],
    }
    report = assemble_report(CASE, analysis, folder, result, [], sample=True)
    return folder, result, replace(report, material_source="内置模拟材料")
