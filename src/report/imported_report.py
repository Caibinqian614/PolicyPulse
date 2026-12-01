"""Reproduce an imported-case report from the inputs archived for that run."""

from dataclasses import replace
from datetime import datetime
from pathlib import Path
import re
from uuid import uuid4

from src.data.artifacts import persist_artifacts
from src.data.imported_cases import ImportedCase
from src.data.imported_market import MARKET_ROOT, read_archived_index_bars, read_archived_market
from src.data.m1_snapshot import json_bytes, sha256
from src.data.policy_case import PolicyCase, imported_policy_input
from src.data.policy_store import PolicyStore
from src.market.event_study import CHINA_TIME, summarize_window
from src.market.trading_calendar import EVENT_PRECISIONS, publication_label
from src.policy.schemas import IMPORTED_INDUSTRIES, Evidence, validate_evidence
from src.report.research_report import IMPORTED_TEMPLATE_VERSION, ResearchReport, add_index_context, assemble_report
from src.report.word_report import render_docx
from src.services.imported_study import IMPORTED_EXPORT_ROOT, list_imported_runs, load_imported_run, load_market_event
from src.services.policy_analysis import review_view, reviewed_industry_handoff
from src.services.research_workspace import read_daily_rows
from src.services.stock_study import read_report_stock_study


REPORT_ROOT = IMPORTED_EXPORT_ROOT.parent.parent / "v02_m9" / "reports"
DEMO_REPORT_ROOT = REPORT_ROOT.parents[1] / "v0_m5" / "reports"


def _archived_review(store: PolicyStore, case: PolicyCase, inputs: dict) -> dict:
    analysis = store.read_analysis(inputs["policy_analysis_id"])
    if (
        analysis["event_id"] != case.event_id or analysis.get("document_version") != case.doc_id
        or inputs["policy_stage_ids"] != [item["llm_run_id"] for item in analysis["stage_runs"]]
    ):
        raise ValueError("归档政策分析与本次运行的案例或模型阶段不符。")
    selected = set(inputs["policy_review_ids"])
    historical = [row for row in analysis["reviews"] if row["review_id"] in selected]
    analysis = review_view({**analysis, "reviews": historical})
    handoff = reviewed_industry_handoff(analysis, case, inputs["industry_codes"])
    if (
        handoff["review_ids"] != inputs["policy_review_ids"]
        or handoff["industry_codes"] != inputs["industry_codes"]
        or len(historical) != len(selected)
    ):
        raise ValueError("归档复核记录与本次运行的行业不符。")

    relevant = [item["effective"] for item in analysis["hypotheses"] if item["review_id"] in selected]
    extraction = analysis["extraction"]
    facts = (item for key in ("policy_tools", "policy_objectives", "target_entities", "conditions")
             for item in extraction.get(key, []))
    for item in (*facts, *relevant):
        validate_evidence([Evidence.model_validate(ref) for ref in item["evidence"]], case)
    return analysis


def build_imported_report(
    imported: ImportedCase, store: PolicyStore, run_id: str,
    market_root: Path = MARKET_ROOT, output_root: Path = IMPORTED_EXPORT_ROOT,
    *, stock_snapshot_ids: dict[str, str] | None = None,
) -> ResearchReport:
    case = imported_policy_input(imported)
    folder, result = load_imported_run(case, run_id, output_root)
    inputs = result["inputs"]
    stock_snapshot_ids = stock_snapshot_ids or {}
    if stock_snapshot_ids.keys() - set(inputs["industry_codes"]):
        raise ValueError("个股快照需对应本次运行的行业。")
    event = load_market_event(case, market_root, revision=inputs["event_revision"])
    if (
        event is None or inputs["event_date"] not in event["candidate_dates"]
        or inputs["event_reference_at"] != event["published_at"]
        or inputs["published_date"] != event["published_date"]
        or inputs["publication_precision"] != event["precision"]
        or inputs["publication_evidence"] != event["evidence"]
        or inputs["calendar_version"] != event["calendar_version"]
        or inputs["analysis_mode"] != event["mode"]
        or inputs["time_confidence"] != event["time_confidence"]
    ):
        raise ValueError("原事件日复核记录缺失或与运行不符。")

    market = read_archived_market(inputs["snapshot_id"], market_root)
    snapshot = market.manifest
    if (
        inputs["prices_sha256"] != snapshot["files"]["closes.json"]
        or inputs["calendar_sha256"] != sha256(json_bytes(snapshot["request"]["sessions"]))
        or inputs["calendar_version"] != snapshot["request"]["calendar_version"]
        or inputs["industry_codes"] != snapshot["request"]["codes"]
        or inputs["quote_sources"] != snapshot["quote_sources"]
        or inputs.get("quote_supplements", {}) != snapshot.get("quote_supplements", {})
        or inputs["calendar_sources"] != snapshot["calendar_sources"]
        or inputs["coverage"] != snapshot["coverage"]
        or inputs["source_errors"] != snapshot["source_errors"]
    ):
        raise ValueError("行情快照和运行清单不一致。")

    analysis = _archived_review(store, case, inputs)
    publication_links = re.findall(r"https?://[^\s，。；、）]+", event["evidence"])
    source_label = "用户提供的来源链接" if imported.source_kind == "text" else "政策原文"
    sources = [(source_label, case.source_url)] if case.source_url else []
    sources.extend(("公开时间依据", url.rstrip(".,;)")) for url in dict.fromkeys(publication_links))
    sources.extend((f"上交所 {year} 年交易日历依据", url) for year, url in inputs["calendar_sources"].items())
    for code, url in inputs["quote_sources"].items():
        label = f"中证指数 · 沪深 300（{code}）" if code == inputs["benchmark_code"] else (
            f"申万宏源研究 · {IMPORTED_INDUSTRIES[code]}（{code}）"
        )
        sources.append((label, url))
    for code, item in inputs.get("quote_supplements", {}).items():
        for url in item["sources"].values():
            sources.append((f"申万宏源研究历史报表 · {IMPORTED_INDUSTRIES[code]}（{code}）", url))

    notes = re.sub(r"https?://[^\s，。；、）]+", "", event["evidence"]).strip()
    source_note = f"材料 {imported.source_name}。"
    if notes:
        source_note += f"公开时间依据 {notes.rstrip('。；; ')}。"
    stages = analysis["stage_runs"]
    versions = "、".join(dict.fromkeys(str(row["prompt_version"]) for row in stages))
    dictionary = "、".join(dict.fromkeys(str(row["dictionary_version"]) for row in stages))
    report_mode_is_descriptive = inputs['analysis_mode'] == 'descriptive'
    extra = (
        ("政策材料版本", case.doc_id),
        ("事件日复核版本", str(inputs["event_revision"])),
        ("核定口径", EVENT_PRECISIONS[inputs["publication_precision"]]),
        ("事件日期置信度", "低" if report_mode_is_descriptive else "高"),
        ("交易日历", inputs["calendar_version"]),
        ("提示词与行业字典", f"{versions} · {dictionary}"),
        ("行情日期", f"{market.trading_dates[0]} 至 {market.trading_dates[-1]}"),
    )
    report = assemble_report(
        case, analysis, folder, result, sources,
        template_version=IMPORTED_TEMPLATE_VERSION, source_note=source_note, extra_metadata=extra,
    )
    codes = (*inputs["industry_codes"], inputs["benchmark_code"])
    add_index_context(report, market, {code: read_archived_index_bars(market, code, market_root) for code in codes})
    for outcome in report.outcomes:
        code = outcome["index_code"]
        daily = [row for row in report.daily_rows if row["index_code"] == code]
        try:
            stock = read_report_stock_study(result, code, daily, market_root, snapshot_id=stock_snapshot_ids.get(code))
        except (OSError, KeyError, TypeError, ValueError):
            outcome["stock_status"] = "个股快照无法读取或校验失败。"
            continue
        if stock is None:
            outcome["stock_status"] = "该运行尚无个股行情快照。"
            continue
        outcome["stocks"] = stock
        for label, key in (("申万个股分类历史", "stock_classifications.xls"),
                           ("申万行业代码表", "industry_codes.xls"), ("腾讯个股日线", "adjusted_stock_quotes")):
            entry = (label, stock["sources"][key])
            if entry not in report.sources:
                report.sources.append(entry)
    candidates = tuple(event["candidate_dates"])
    reference_runs = _alternate_references(case, report, candidates, market_root, output_root)
    return replace(report, publication_label=publication_label(event), reference_dates=candidates,
                   reference_runs=reference_runs, material_source=case.source_url or imported.source_name,
                   market_coverage=inputs["coverage"])


def _alternate_references(
    case: PolicyCase, report: ResearchReport, candidates: tuple[str, ...], market_root: Path, output_root: Path,
) -> dict:
    if len(candidates) < 2:
        return {}
    inputs = report.inputs
    remaining = set(candidates) - {inputs["event_date"]}
    fields = ("event_revision", "analysis_mode", "policy_analysis_id", "policy_review_ids", "industry_codes",
              "event_window", "estimation_window", "benchmark_code", "algorithm_version", "calendar_version")
    comparable = {}
    for result in list_imported_runs(case, output_root):
        other = result["inputs"]
        date = other["event_date"]
        if date not in remaining or any(other.get(key) != inputs.get(key) for key in fields):
            continue
        try:
            snapshot = read_archived_market(other["snapshot_id"], market_root)
            if (other["prices_sha256"] != snapshot.manifest["files"]["closes.json"]
                    or other["calendar_sha256"] != sha256(json_bytes(snapshot.manifest["request"]["sessions"]))):
                continue
            details = {}
            for code in inputs["industry_codes"]:
                daily = read_daily_rows(output_root / result["run_id"], result, code)
                main = [row for row in daily if int(row["relative_day"]) >= 0]
                details[code] = {**summarize_window(main),
                                 "dates": (main[0]["trade_date"], main[-1]["trade_date"])}
            comparable[date] = {"run_id": result["run_id"], "snapshot_id": other["snapshot_id"], "industries": details}
            remaining.remove(date)
            if not remaining:
                break
        except (OSError, KeyError, TypeError, ValueError):
            continue
    return comparable


def archive_imported_docx(report: ResearchReport, root: Path = REPORT_ROOT) -> bytes:
    return archive_docx(report, root)


def archive_docx(report: ResearchReport, root: Path) -> bytes:
    imported = report.template_version == IMPORTED_TEMPLATE_VERSION
    report_id = ("m9-report-" if imported else "v0-report-") + uuid4().hex[:20]
    current = replace(report, export_id=report_id, export_filename=report.file_name,
                      generated_at=datetime.now(CHINA_TIME).isoformat(timespec="seconds"))
    body = render_docx(current)
    manifest = {
        "report_id": report_id, "run_id": report.run_id, "event_id": report.inputs["event_id"],
        "document_version": report.material_id, "snapshot_id": report.inputs["snapshot_id"],
        "policy_review_ids": report.inputs["policy_review_ids"], "event_window": report.inputs["event_window"],
        "report_industry_codes": [row["index_code"] for row in report.outcomes],
        "report_policy_review_ids": [row["review_id"] for row in report.hypotheses],
        "stock_snapshot_ids": {row["index_code"]: row["stocks"]["snapshot_id"]
                               for row in report.outcomes if "stocks" in row},
        "reference_run_ids": {date: ref["run_id"] for date, ref in report.reference_runs.items()},
        "template_version": report.template_version, "generated_at": current.generated_at,
        "filename": report.file_name, "sha256": sha256(body),
    }
    persist_artifacts(root, report_id, {"manifest.json": json_bytes(manifest), report.file_name: body})
    return body
