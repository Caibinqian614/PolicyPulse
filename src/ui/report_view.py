"""Preview and download the report associated with one quantitative run."""

from pathlib import Path
import sqlite3
from collections.abc import Callable

import streamlit as st
import plotly.graph_objects as go

from src.data.imported_cases import ImportedCase
from src.data.imported_market import MARKET_ROOT
from src.data.policy_case import PolicyCase
from src.data.policy_store import PolicyStore
from src.report.imported_report import DEMO_REPORT_ROOT, archive_docx, archive_imported_docx, build_imported_report
from src.report.presentation import (
    Charts, Metadata, METHOD_SOURCE, Table, chart_notes, report_header, report_headline, report_sections, report_title,
)
from src.report.research_report import ResearchReport, build_research_report
from src.services.imported_study import list_imported_runs, load_imported_run
from src.services.stock_study import list_stock_snapshot_ids
from src.ui.market_view import _ar_chart, _car_chart, _returns_chart, render_market_result


DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
CURRENT = "current"


def _render_charts(block: Charts, key: str) -> None:
    notes = chart_notes(block)
    st.markdown("**图 1　累计实际收益与累计异常收益**")
    actual = _returns_chart(block.daily, block.name)
    actual.add_trace(_car_chart(block.daily).data[0].update(
        name="CAR", showlegend=True, line={"color": "#B95336", "dash": "dash"},
    ))
    st.plotly_chart(actual, key=f"{key}_returns")
    st.caption(notes[0])
    st.markdown("**图 2　每日 AR 及事件分段**")
    st.plotly_chart(_ar_chart(block.daily), key=f"{key}_ar")
    st.caption(notes[1])
    if block.breadth:
        st.markdown("**图 3　逐日个股涨跌分布**")
        fig = go.Figure()
        dates = [row["trade_date"] for row in block.breadth]
        counts = [row["count"] for row in block.breadth]
        missing = [block.members - count for count in counts]
        for field, label, color in (("up", "上涨", "#B95336"), ("down", "下跌", "#176B72"),
                                    ("flat", "持平", "#64748B"), ("missing", "缺数", "#BAC1CA")):
            values = missing if field == "missing" else [row[field] for row in block.breadth]
            fig.add_bar(name=label, x=dates, y=values, marker_color=color)
        fig.update_layout(barmode="stack", height=280, yaxis_title="股票数", hovermode="x unified", margin={"t": 15})
        fig.update_xaxes(type="category")
        st.plotly_chart(fig, key=f"{key}_breadth")
        st.caption(notes[2])


def _render_blocks(blocks, run_id: str) -> None:
    for block in blocks:
        if isinstance(block, Table):
            if block.rows:
                st.table([dict(zip(block.headings, row)) for row in block.rows])
        elif isinstance(block, Charts):
            _render_charts(block, f"report_{run_id}_{block.code}")
        elif isinstance(block, tuple):
            st.markdown(f"**{block[0]}**")
        elif isinstance(block, Metadata):
            for label, value in block.rows:
                st.caption(f"{label}　{value}")
        else:
            st.text(block)


def _render_preview(report: ResearchReport, download: Callable[[], bytes], key: str) -> None:
    st.subheader(report_title(report))
    st.text(report_headline(report))
    _render_blocks([report_header(report)], report.run_id)
    if report.descriptive:
        st.info("描述性观察。本次结果以所选参考交易日计算。")
    st.download_button(
        "下载研究报告（DOCX）", data=download, file_name=report.file_name,
        mime=DOCX_MIME, key=key, on_click="ignore", type="primary",
    )
    for level, (heading, blocks) in enumerate(report_sections(report)):
        if level == 0:
            st.markdown(f"**{heading}**")
            _render_blocks(blocks, report.run_id)
        else:
            with st.expander(heading):
                _render_blocks(blocks, report.run_id)
                if heading.startswith("附录一"):
                    st.link_button(*METHOD_SOURCE)
                if heading.startswith("附录二"):
                    for name, url in report.sources:
                        st.link_button(name, url)


def _industry_choice(rows: list[dict], run_id: str) -> str:
    labels = {row["index_code"]: f"{row['index_name']}（{row['index_code']}）" for row in rows}
    if len(labels) == 1:
        return next(iter(labels))
    return st.selectbox("报告行业", list(labels), format_func=labels.__getitem__, key=f"report_industry_{run_id}")


def render_report(
    manifest: dict | None, case: PolicyCase | None, analysis: dict | None,
    saved: tuple[Path, dict] | None, snapshot_folder: Path | None = None,
) -> None:
    st.header("研究报告")
    if manifest is None or case is None or analysis is None or saved is None:
        st.info("确认行业并在「市场反应」中完成运行后，可预览并下载对应报告。")
        return

    folder, result = saved
    try:
        report = build_research_report(manifest, case, analysis, folder, result, snapshot_folder=snapshot_folder)
    except (OSError, KeyError, TypeError, ValueError) as error:
        st.error(f"报告暂不可用。{error}")
        return

    if len(report.outcomes) > 1:
        report = report.for_industry(_industry_choice(report.outcomes, report.run_id))
    _render_preview(report, lambda: archive_docx(report, DEMO_REPORT_ROOT), f"v0_report_{report.run_id}")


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
        folder, result = load_imported_run(case, run_id)
        code = _industry_choice(result["industries"], run_id)
        snapshots = list_stock_snapshot_ids(MARKET_ROOT, run_id, code)
        stock_id = None
        if snapshots:
            stock_id = st.selectbox(
                "报告个股快照", [None, *snapshots],
                format_func=lambda value: value or "报告默认绑定", key=f"report_stock_{run_id}_{code}",
                help="默认绑定在首次读取有效快照时建立。按导出清单中的快照 ID 选择历史版本。",
            )
        report = build_imported_report(imported, store, run_id, stock_snapshot_ids={code: stock_id} if stock_id else None)
    except (OSError, sqlite3.Error, KeyError, TypeError, ValueError) as error:
        st.error(f"报告暂不可用。{error}")
        return

    if len(report.outcomes) > 1:
        report = report.for_industry(code)
    _render_preview(report, lambda: archive_imported_docx(report), f"m9_report_{report.run_id}")
    if selection != CURRENT:
        with st.expander("归档运行图表与逐日结果"):
            render_market_result(folder, result, widget_key=f"m9_history_{report.run_id}", market_root=MARKET_ROOT)
