"""Build a report from the selected event-study run and its precise review inputs."""

from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from math import isclose
from pathlib import Path

from config.settings import APP_VERSION, ESTIMATION_WINDOW, INDUSTRY_TAXONOMY, MARKET_BENCHMARK
from src.data.imported_market import parse_index_bars
from src.data.market_snapshot import MarketSnapshot, read_market_snapshot
from src.data.policy_case import PolicyCase
from src.market.event_study import CAR_EPSILON, summarize_window
from src.market.index_diagnostics import calculate_index_diagnostics, historical_percentile
from src.services.policy_analysis import reviewed_industry_handoff
from src.services.research_workspace import read_daily_rows


TEMPLATE_VERSION = "v0-report-5"
IMPORTED_TEMPLATE_VERSION = "m9-report-5"
DIRECTIONS = {"positive": "正向", "negative": "负向", "mixed": "混合", "unclear": "不明确"}
RELATIONSHIPS = {"direct": "直接", "indirect": "间接"}
STATUS = {
    "complete": "完整",
    "incomplete_window": "事件窗口缺数",
    "insufficient_observations": "估计样本不足",
    "rank_deficient": "市场模型不满秩",
    "nonfinite_fit": "回归参数不可用",
}
LIMITATION = (
    "市场模型以沪深 300 收益估计正常收益。同期消息、其他市场因素和窗口选择"
    "均可能影响观察结果，政策的因果效应需要另行识别。"
)


@dataclass(frozen=True)
class ResearchReport:
    title: str
    run_id: str
    inputs: dict
    event_window: tuple[str, str]
    generated_at: str
    policy_tools: list[dict]
    hypotheses: list[dict]
    outcomes: list[dict]
    daily_rows: list[dict]
    sources: list[tuple[str, str]]
    model: str
    sample: bool
    template_version: str = TEMPLATE_VERSION
    pages: dict[str, int] = field(default_factory=dict)
    source_note: str = ""
    extra_metadata: tuple[tuple[str, str], ...] = ()
    policy_context: dict = field(default_factory=dict)
    publication_label: str = ""
    reference_dates: tuple[str, ...] = ()
    reference_runs: dict = field(default_factory=dict)
    market_coverage: dict = field(default_factory=dict)
    material_id: str = ""
    material_source: str = ""
    material_coverage: str = ""
    export_id: str = ""
    export_filename: str = ""
    selected_industry: str = ""

    def for_industry(self, code: str) -> "ResearchReport":
        outcomes = [row for row in self.outcomes if row["index_code"] == code]
        if not outcomes:
            raise ValueError("所选行业不属于此报告运行。")
        other_codes = set(self.inputs["industry_codes"]) - {code}
        sources = [(label, url) for label, url in self.sources
                   if not any(label.endswith(f"（{other}）") for other in other_codes)]
        return replace(
            self, outcomes=outcomes,
            daily_rows=[row for row in self.daily_rows if row["index_code"] == code],
            hypotheses=[row for row in self.hypotheses if row["industry_code"] == code],
            sources=sources,
            selected_industry=code,
        )

    @property
    def descriptive(self) -> bool:
        return self.inputs.get("analysis_mode") == "descriptive"

    @property
    def file_name(self) -> str:
        sector = f"_{self.selected_industry}" if self.selected_industry and len(self.inputs["industry_codes"]) > 1 else ""
        if self.template_version == IMPORTED_TEMPLATE_VERSION:
            left, right = self.inputs["event_window"]
            window = f"m{abs(left)}_p{right}"
            return f"{self.inputs['event_id']}_{self.run_id}{sector}_{window}_report.docx"
        prefix = "PolicyPulse_隔离验收样例" if self.sample else "PolicyPulse"
        return f"{prefix}_{self.inputs['event_date']}_{self.run_id}{sector}.docx"

    @property
    def scope(self) -> str:
        benchmark = f"{MARKET_BENCHMARK[0]}（{self.inputs['benchmark_code']}）"
        start, end = self.event_window
        date_label = "参考交易日" if self.descriptive else "事件日"
        return f"{date_label} {self.inputs['event_date']}  ·  事件窗 {start} 至 {end}  ·  市场基准 {benchmark}"

    @property
    def overview(self) -> str:
        completed = [
            f"{row['index_name']}（{row['index_code']}）{format_percent(row['car'])}"
            for row in self.outcomes if row["status"] == "complete"
        ]
        text = "窗口累计异常收益为" + "、".join(completed) + "。"
        incomplete = [row["index_name"] for row in self.outcomes if row["status"] != "complete"]
        if incomplete:
            text += "、".join(incomplete) + "的结果覆盖或估计条件不足。"
        return text


def format_percent(value: str | float | None) -> str:
    return "—" if value is None or value == "" else f"{float(value):+.4%}"


def format_coefficient(value: float | None) -> str:
    return "—" if value is None else f"{value:.6f}"


def _direction_comparison(row: dict, hypotheses: list[dict], inputs: dict) -> str:
    if inputs["analysis_mode"] == "descriptive":
        return "方向无法直接比较（描述性观察）"
    if row["status"] != "complete" or row["car"] is None:
        return "方向无法直接比较（行情或有效观测不足）"
    directions = {item["direction"] for item in hypotheses if item["industry_code"] == row["index_code"]}
    if "mixed" in directions or {"positive", "negative"} <= directions:
        return "方向无法直接比较（复核假设为混合方向）"
    if directions not in ({"positive"}, {"negative"}):
        return "方向无法直接比较（复核假设方向不明确）"
    if abs(row["car"]) <= inputs["car_epsilon"]:
        return "方向无法直接比较（CAR 接近零）"
    observed = "positive" if row["car"] > 0 else "negative"
    expected = next(iter(directions))
    label = "一致" if observed == expected else "不一致"
    return f"{label}（假设{DIRECTIONS[expected]}，观察{DIRECTIONS[observed]}）"


def build_research_report(
    manifest: dict, case: PolicyCase, analysis: dict, folder: Path, result: dict, *, sample: bool = False,
    snapshot_folder: Path | None = None,
) -> ResearchReport:
    inputs = result["inputs"]
    handoff = reviewed_industry_handoff(analysis, case, inputs["industry_codes"])
    expected = {
        "industry_selection": "reviewed_policy",
        "policy_analysis_id": handoff["analysis_id"],
        "policy_review_ids": handoff["review_ids"],
        "snapshot_id": handoff["snapshot_id"],
        "event_id": handoff["event_id"],
        "event_date": manifest["event_date"],
        "calendar_sha256": manifest["files"]["trade_calendar.csv"],
        "prices_sha256": manifest["files"]["market_daily.csv"],
    }
    if (
        manifest["snapshot_id"] != case.snapshot_id
        or result["run_id"] != folder.name
        or any(inputs.get(key) != value for key, value in expected.items())
    ):
        raise ValueError("报告需要与当前快照、行业复核及运行清单一致。")
    sources = [
        ("中国证监会政策实录", case.source_url),
        ("发布会时间依据", manifest["time_evidence"]["schedule_url"]),
        ("上海证券交易所交易日历依据", manifest["calendar_source"]),
    ]
    index_sources = {row["index_code"]: row for row in manifest["series"]}
    for code in (*handoff["industry_codes"], inputs["benchmark_code"]):
        meta = index_sources[code]
        url = manifest["sources"][f"{code}.json"]["url"]
        sources.append((f"{meta['provider']} · {meta['index_name']}（{code}）", url))
    report = assemble_report(case, analysis, folder, result, sources, sample=sample)
    coverage = {
        code: {"expected": meta["required_rows"], "observed": meta["required_rows"] - meta["missing_required"],
               "duplicates": meta["duplicate_dates"]}
        for code, meta in index_sources.items() if "required_rows" in meta
    }
    if coverage:
        report = replace(report, market_coverage=coverage, extra_metadata=(
            ("行情日期", f"{manifest['span_start']} 至 {manifest['span_end']}"),
            ("交易日历", f"M1 归档日历 · {inputs['calendar_sha256']}"),
        ))
    if snapshot_folder is not None:
        snapshot = read_market_snapshot(snapshot_folder, manifest)
        bars = {code: parse_index_bars(snapshot, code, (snapshot_folder / "raw" / f"{code}.json").read_bytes())
                for code in (*handoff["industry_codes"], inputs["benchmark_code"])}
        add_index_context(report, snapshot, bars)
    return report


def _window_rows(daily: list[dict], start: int, end: int) -> dict:
    rows = [row for row in daily if start <= int(row["relative_day"]) <= end]
    return {
        "offsets": (start, end),
        "dates": (rows[0]["trade_date"], rows[-1]["trade_date"]) if rows else None,
        **summarize_window(rows),
    }


def add_index_context(report: ResearchReport, snapshot: MarketSnapshot, bars: dict) -> None:
    inputs = {"estimation_window": ESTIMATION_WINDOW, **report.inputs}
    benchmark = inputs["benchmark_code"]
    for outcome in report.outcomes:
        code = outcome["index_code"]
        daily = [row for row in report.daily_rows if row["index_code"] == code]
        first = snapshot.trading_dates.index(date.fromisoformat(daily[0]["trade_date"]))
        if first:
            day = snapshot.trading_dates[first - 1]
            outcome["base_close"] = {
                "trade_date": day.isoformat(),
                "industry_close": snapshot.prices[code].get(day),
                "benchmark_close": snapshot.prices[benchmark].get(day),
            }
        outcome["index_metrics"] = calculate_index_diagnostics(
            snapshot, inputs, outcome, daily, {key: bars[key] for key in (code, benchmark)},
        )
        main = outcome["main_window"]
        outcome["main_history"] = historical_percentile(snapshot, inputs, outcome, main["offsets"], main["car"])


def assemble_report(
    case: PolicyCase, analysis: dict, folder: Path, result: dict, sources: list[tuple[str, str]],
    *, sample: bool = False, template_version: str = TEMPLATE_VERSION, source_note: str = "",
    extra_metadata: tuple[tuple[str, str], ...] = (),
) -> ResearchReport:
    inputs = result["inputs"]
    if result["status"] not in {"complete", "partial"}:
        raise ValueError("至少一个行业具有完整的市场结果后才能生成报告。")

    summaries = {row["index_code"]: row for row in result["industries"]}
    if set(summaries) != set(inputs["industry_codes"]) or len(summaries) != len(result["industries"]):
        raise ValueError("运行清单中的行业汇总与所选行业不一致。")
    daily_rows = []
    outcomes = []
    window = None
    left, right = inputs["event_window"]
    for code in inputs["industry_codes"]:
        daily = read_daily_rows(folder, result, code)
        summary = summaries[code]
        final_car = daily[-1]["car"]
        if summary["status"] == "complete" and (
            not final_car
            or summary["car"] is None
            or not isclose(float(final_car), summary["car"], rel_tol=0, abs_tol=1e-12)
        ):
            raise ValueError("行业汇总 CAR 与逐日运行结果不一致。")
        dates = (daily[0]["trade_date"], daily[-1]["trade_date"])
        if window is not None and dates != window:
            raise ValueError("报告中的行业事件窗口不一致。")
        window = dates
        event_day = next(row for row in daily if row["relative_day"] == "0")
        outcomes.append({
            **summary,
            "event_ar": event_day["abnormal_return"],
            "event_return": event_day["actual_return"],
            "window_actual_return": daily[-1]["cumulative_actual_return"],
            "main_window": _window_rows(daily, 0, right),
            "full_window": _window_rows(daily, left, right),
            "phases": [
                (label, _window_rows(daily, start, end))
                for label, start, end in (
                    ("事件日前", left, -1), ("事件日", 0, 0), ("随后首个交易日", 1, 1),
                    ("后续交易日", 2, max(5, right)),
                )
            ],
        })
        daily_rows.extend({"index_name": summary["index_name"], **row} for row in daily)

    if not any(row["status"] == "complete" for row in outcomes):
        raise ValueError("运行清单中没有可用于报告的完整行业结果。")

    decisions = {row["review_id"]: row for row in analysis["reviews"]}
    hypotheses = [
        {
            **item["effective"],
            "hypothesis_id": item["hypothesis_id"],
            "industry_name": item["industry_name"],
            "review_id": item["review_id"],
            "reviewer": decisions[item["review_id"]]["reviewer"],
            "review_status": item["review_status"],
        }
        for item in analysis["hypotheses"] if item["review_id"] in inputs["policy_review_ids"]
    ]
    stage = analysis["stage_runs"][-1]
    model = stage.get("returned_model") or stage.get("requested_model") or "未记录"

    direction_inputs = {"analysis_mode": "standard", "car_epsilon": CAR_EPSILON, **inputs}
    for row in outcomes:
        row["direction_comparison"] = _direction_comparison(row, hypotheses, direction_inputs)

    return ResearchReport(
        title=case.title, run_id=result["run_id"], inputs=inputs, event_window=window,
        generated_at=datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        policy_tools=analysis["extraction"]["policy_tools"], hypotheses=hypotheses,
        outcomes=outcomes, daily_rows=daily_rows, sources=sources, model=model, sample=sample,
        template_version=template_version, pages=case.pages, source_note=source_note, extra_metadata=extra_metadata,
        material_id=case.doc_id, material_source=case.source_url, material_coverage=case.coverage_note,
        policy_context={key: analysis["extraction"].get(key, [])
                        for key in ("policy_objectives", "target_entities", "conditions", "uncertainties")},
    )


def report_metadata(report: ResearchReport) -> list[tuple[str, str]]:
    inputs = report.inputs
    return [
        ("案例", inputs["event_id"]),
        (
            ("公开时点" if inputs["event_reference_at"] else "公开日期")
            if report.template_version == IMPORTED_TEMPLATE_VERSION else "事件时点",
            inputs["event_reference_at"] or inputs.get("published_date", "待确认"),
        ),
        ("申万分类", INDUSTRY_TAXONOMY),
        ("模型", report.model),
        *((("模型阶段", "、".join(map(str, inputs["policy_stage_ids"]))),) if inputs.get("policy_stage_ids") else ()),
        ("政策分析", inputs["policy_analysis_id"]),
        ("人工复核", "、".join(str(item["review_id"]) for item in report.hypotheses)),
        ("行情快照", inputs["snapshot_id"]),
        ("量化运行", report.run_id),
        ("版本", f"PolicyPulse {APP_VERSION} · {report.template_version} · {inputs['algorithm_version']}"),
        *report.extra_metadata,
        ("生成时间", report.generated_at),
        *((
            ("导出编号", report.export_id), ("导出文件", report.export_filename), ("文件校验", "SHA-256 见同批导出清单"),
        ) if report.export_id else ()),
    ]
