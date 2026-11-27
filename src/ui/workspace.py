import sqlite3
from pathlib import Path

import streamlit as st

from config.settings import APP_NAME, APP_VERSION, DEMO_CASE_TITLE
from src.data.imported_cases import CASES_DB, ImportedCase, list_imported_cases, load_imported_case
from src.data.m1_snapshot import DATA_ROOT, load_active_snapshot, verify_snapshot
from src.data.policy_case import PolicyCase, imported_policy_input, read_policy_case
from src.data.policy_store import DB_PATH, IMPORTED_POLICY_DB, PolicyStore
from src.services.event_study_run import EXPORT_ROOT
from src.services.research_workspace import load_case_analysis
from src.ui.case_view import CASE_LIBRARY, DEMO_CASE, NEW_CASE, render_case_library, render_imported_case, render_new_case
from src.ui.imported_market_view import render_imported_market
from src.ui.market_view import render_market
from src.ui.offline_demo_view import render_offline_demo
from src.ui.policy_view import render_policy
from src.ui.report_view import render_imported_reports, render_report


WORKSPACE_TABS = ("案例与资料", "政策识别与复核", "市场反应", "研究报告")


def render_m1_snapshot(manifest: dict, case: PolicyCase) -> None:
    evidence = manifest["time_evidence"]
    st.caption(
        f"案例 {manifest['event_id']} · 事件日 {manifest['event_date']}"
        f" · 时间可信度 {manifest['time_confidence']}"
    )
    st.markdown(
        "**公开时间（北京时间）** "
        f"开会 `{evidence['conference_open_at'][11:19]}`，"
        f"政策宣布段落时标 `{evidence['announcement_marker_at'][11:19]}`。"
    )
    st.markdown(
        f"[证监会实录]({evidence['transcript_url']}) · "
        f"[开会时间依据]({evidence['schedule_url']}) · "
        f"[上交所休市公告]({manifest['calendar_source']})"
    )
    with st.expander(f"查看政策原文段落（{manifest['policy_paragraphs']} 段）"):
        paragraphs = [f"{tag}  {text}" for tag, text in case.paragraphs.items()]
        st.text_area("政策原文", value="\n\n".join(paragraphs), height=400, disabled=True)

    st.subheader("行情覆盖")
    st.caption(
        f"交易日覆盖 {manifest['span_start']} 至 {manifest['span_end']}"
        f" · T-121 至 T+1 为 {manifest['required_start']} 至 {manifest['required_end']}"
    )
    st.table([
        {
            "指数": f"{series['index_name']} {series['index_code']}",
            "来源": series["provider"],
            "有效日线": series["rows"],
            "所需交易日": series["required_rows"],
            "缺失": series["missing_required"],
            "重复": series["duplicate_dates"],
        }
        for series in manifest["series"]
    ])
    st.caption(f"快照 {manifest['snapshot_id']} · 生成于 {manifest['prepared_at']}")


def render_workspace(
    store_path: Path = DB_PATH, output_root: Path = EXPORT_ROOT, cases_path: Path = CASES_DB,
    imported_store_path: Path = IMPORTED_POLICY_DB,
) -> None:
    st.title(APP_NAME)
    st.caption(f"A 股政策事件研究 · {APP_VERSION}")

    demo_label = ("体验示例 · 2024-09-24 金融政策发布会" if (DATA_ROOT / "latest.json").is_file()
                  else "离线演示 · 金融支持工具模拟政策")
    labels = {DEMO_CASE: demo_label, CASE_LIBRARY: "案例列表", NEW_CASE: "新建分析"}
    cases = []
    try:
        cases = list_imported_cases(cases_path)
        labels.update(cases)
    except (OSError, sqlite3.Error):
        st.error("暂时无法读取已保存案例，请检查案例数据库。")

    next_case = st.session_state.pop("m6_next_case", None)
    left, library, right = st.columns([5, 1, 1], vertical_alignment="bottom")
    with library:
        if st.button("案例列表", key="m9_case_library"):
            next_case = CASE_LIBRARY
    with right:
        if st.button("新建分析", key="m6_start"):
            next_case = NEW_CASE
    if next_case in labels:
        st.session_state["m6_active_case"] = next_case
    elif "m6_active_case" not in st.session_state:
        bookmarked = st.query_params.get("case", DEMO_CASE)
        st.session_state["m6_active_case"] = bookmarked if bookmarked in labels else DEMO_CASE
    elif st.session_state["m6_active_case"] not in labels:
        st.session_state["m6_active_case"] = DEMO_CASE
    with left:
        selected = st.selectbox("当前案例", list(labels), format_func=labels.__getitem__, key="m6_active_case")
    if st.query_params.get("case") != selected:
        st.query_params["case"] = selected
        if "run" in st.query_params:
            del st.query_params["run"]
    if notice := st.session_state.pop("m6_notice", None):
        st.success(notice)

    if selected == NEW_CASE:
        render_new_case(cases_path)
    elif selected == CASE_LIBRARY:
        render_case_library(cases)
    elif selected == DEMO_CASE:
        _render_demo_workspace(store_path, output_root)
    else:
        try:
            case = load_imported_case(cases_path, selected)
        except (OSError, sqlite3.Error, TypeError, ValueError):
            st.error("已保存的案例暂时无法打开。")
        else:
            if case is not None:
                _render_imported_workspace(case, imported_store_path)
            else:
                st.info("当前案例已不可用，请在上方选择其他案例。")


def _render_imported_workspace(imported: ImportedCase, store_path: Path) -> None:
    material, policy, market, reports = st.tabs(
        WORKSPACE_TABS, key=f"workspace_tab_{imported.case_id}", on_change="rerun",
    )
    case = imported_policy_input(imported)
    store = analysis = None
    if material.open:
        with material:
            render_imported_case(imported)
    with policy:
        try:
            store = PolicyStore(store_path)
            analysis = render_policy(store, case, load_case_analysis(store, case))
        except (OSError, sqlite3.Error, KeyError, ValueError):
            st.error("政策复核工作区暂时无法读取。请检查本地分析数据库。")
    saved = None
    with market:
        if store is not None:
            saved = render_imported_market(store, imported, case, analysis)
    with reports:
        if store is not None:
            render_imported_reports(imported, case, store, saved)


def _render_demo_workspace(store_path: Path, output_root: Path) -> None:
    case_tab, policy, market, report = st.tabs(
        WORKSPACE_TABS, key=f"workspace_tab_{DEMO_CASE}", on_change="rerun",
    )

    case = manifest = snapshot_folder = None
    offline_demo = False
    with case_tab:
        try:
            snapshot_folder, manifest = load_active_snapshot()
            verify_snapshot(snapshot_folder, manifest)
            case = read_policy_case(snapshot_folder, manifest)
        except FileNotFoundError as error:
            offline_demo = not (DATA_ROOT / "latest.json").exists()
            if not offline_demo:
                st.error(f"M1 快照文件缺失。{error}")
        except (OSError, KeyError, ValueError) as error:
            st.error(f"M1 快照未通过校验。{error}")
        else:
            st.header(DEMO_CASE_TITLE)
            if case_tab.open:
                render_m1_snapshot(manifest, case)

    if offline_demo:
        render_offline_demo(case_tab, policy, market, report)
        return

    analysis = store = None
    with policy:
        if case is None:
            st.info("请先准备 M1 案例与资料。")
        else:
            try:
                store = PolicyStore(store_path)
                analysis = render_policy(store, case, load_case_analysis(store, case))
            except (OSError, sqlite3.Error, KeyError, ValueError) as error:
                st.error(f"政策复核工作区未能载入。{error}")

    saved = None
    with market:
        if case is None or store is None:
            st.info("案例和复核资料就绪后可运行市场分析。")
        else:
            try:
                saved = render_market(store, case, analysis, output_root)
            except sqlite3.Error as error:
                st.error(f"行业复核记录未能读出。{error}")

    with report:
        render_report(manifest, case, analysis, saved, snapshot_folder)
