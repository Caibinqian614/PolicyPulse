"""Preview and download the report associated with one quantitative run."""

from pathlib import Path
import sqlite3

import streamlit as st

from src.data.imported_cases import ImportedCase
from src.data.imported_market import MARKET_ROOT
from src.data.policy_case import PolicyCase
from src.data.policy_store import PolicyStore
from src.report.imported_report import archive_imported_docx, build_imported_report
from src.report.research_report import (
    IMPORTED_TEMPLATE_VERSION, LIMITATION, ResearchReport, build_research_report, evidence_tags, format_percent,
)
from src.report.word_report import render_docx
from src.services.imported_study import list_imported_runs, load_imported_run
from src.ui.market_view import render_market_result


DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
CURRENT = "current"


def _render_preview(report: ResearchReport) -> None:
    imported = report.template_version == IMPORTED_TEMPLATE_VERSION
    if imported:
        st.text(report.title)
    else:
        st.subheader(report.title)
    st.caption(report.scope)
    if report.descriptive:
        st.info("描述性观察。本次结果以所选参考交易日计算。")
    st.write(report.overview)
    rows = []
    for row in report.outcomes:
        item = {
            "行业": f"{row['index_name']} {row['index_code']}",
            "有效估计观测": row["n_obs"],
            "事件日 AR": format_percent(row["event_ar"]),
            "窗口 CAR": format_percent(row["car"]),
            "窗口实际收益": format_percent(row["window_actual_return"]),
        }
        if imported:
            item["方向对照"] = row["direction_comparison"]
        rows.append(item)
    st.table(rows)
    st.caption(f"运行 {report.run_id} · 行情 {report.inputs['snapshot_id']} · 政策分析 {report.inputs['policy_analysis_id']}")
    with st.expander("已复核假设与原文定位"):
        for item in report.hypotheses:
            st.text(f"{item['industry_name']} {item['industry_code']} · {item['hypothesis_id']}")
            st.text(item["mechanism"])
            st.caption(f"段落 {evidence_tags(item, report.pages)} · 复核 {item['review_id']}")
    st.caption(LIMITATION)


def render_report(
    manifest: dict | None, case: PolicyCase | None, analysis: dict | None,
    saved: tuple[Path, dict] | None,
) -> None:
    st.header("研究报告")
    if manifest is None or case is None or analysis is None or saved is None:
        st.info("确认行业并在「市场反应」中完成运行后，可预览并下载对应报告。")
        return

    folder, result = saved
    try:
        report = build_research_report(manifest, case, analysis, folder, result)
        document = render_docx(report)
    except (OSError, KeyError, TypeError, ValueError) as error:
        st.error(f"报告暂不可用。{error}")
        return

    _render_preview(report)
    st.download_button(
        "下载研究报告（DOCX）", data=document, file_name=report.file_name,
        mime=DOCX_MIME, key=f"v0_report_{report.run_id}", on_click="ignore", type="primary",
    )


def render_imported_reports(
    imported: ImportedCase, case: PolicyCase, store: PolicyStore, saved: tuple[Path, dict] | None,
) -> None:
    st.header("研究报告")
    options = {CURRENT: "当前市场反应运行"}
    for entry in list_imported_runs(case):
        inputs = entry["inputs"]
        left, right = inputs["event_window"]
        status = {"complete": "完整", "partial": "部分完成", "blocked": "阻断"}.get(entry["status"], "状态未知")
        mode = "描述性" if inputs["analysis_mode"] == "descriptive" else "标准"
        options[entry["run_id"]] = f"{inputs['event_date']} · [{left:+d},{right:+d}] · {mode} · {status} · {entry['run_id']}"

    key = f"m9_report_choice_{case.event_id}"
    requested = st.query_params.get("run")
    if key not in st.session_state:
        st.session_state[key] = requested if requested in options else CURRENT
    elif st.session_state[key] not in options:
        st.session_state[key] = CURRENT
    if requested and requested not in options:
        st.info("该运行编号无法在当前案例打开。")
    selection = st.selectbox("报告运行", list(options), format_func=options.__getitem__, key=key)
    if selection == CURRENT:
        if "run" in st.query_params:
            del st.query_params["run"]
        if saved is None:
            st.info("在「市场反应」完成一次运行，或从上方选择已归档运行。")
            return
        run_id = saved[1]["run_id"]
    else:
        run_id = selection
        if requested != run_id:
            st.query_params["run"] = run_id
        st.caption("正在查看已归档运行。")

    try:
        report = build_imported_report(imported, store, run_id)
        if selection != CURRENT:
            folder, result = load_imported_run(case, run_id)
    except (OSError, sqlite3.Error, KeyError, TypeError, ValueError) as error:
        st.error(f"报告暂不可用。{error}")
        return

    _render_preview(report)
    st.download_button(
        "下载研究报告（DOCX）", data=lambda: archive_imported_docx(report), file_name=report.file_name,
        mime=DOCX_MIME, key=f"m9_report_{report.run_id}", on_click="ignore", type="primary",
    )
    if selection != CURRENT:
        with st.expander("归档运行图表与逐日结果"):
            render_market_result(folder, result, widget_key=f"m9_history_{report.run_id}", market_root=MARKET_ROOT)
