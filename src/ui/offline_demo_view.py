"""Show and export the bundled, simulated demonstration."""

import streamlit as st

from src.report.imported_report import archive_docx
from src.services.event_study_run import INDUSTRIES
from src.services.offline_demo import CASE, DEMO_ROOT, demo_candidate, run_offline_demo
from src.ui.market_view import render_market_result
from src.ui.report_view import _industry_choice, _render_preview


def render_offline_demo(case_tab, policy_tab, market_tab, report_tab) -> None:
    with case_tab:
        st.header(CASE.title)
        st.info(CASE.coverage_note)
        if case_tab.open:
            for paragraph_id, text in CASE.paragraphs.items():
                st.text(f"{paragraph_id}　{text}")

    with policy_tab:
        st.header("政策识别与复核")
        st.caption("候选和引文为内置演示材料。请核对原文后选择要纳入市场分析的行业。")
        for code, name in INDUSTRIES.items():
            candidate = demo_candidate(code)
            evidence = candidate["evidence"][0]
            st.markdown(f"**{name}（模拟）**")
            st.text(candidate["mechanism"])
            st.caption(f"{evidence['paragraph_id']}　{evidence['quote']}")
        selected = st.multiselect(
            "确认纳入演示的行业", list(INDUSTRIES), default=list(INDUSTRIES),
            format_func=INDUSTRIES.__getitem__, key="offline_demo_industries",
        )

    saved = None
    with market_tab:
        st.header("市场反应")
        st.caption("演示行情 · 三日事件窗 · 沪深 300 模拟基准")
        requested = st.button("运行市场分析", disabled=not selected, key="offline_demo_run", type="primary")
        if requested:
            st.session_state["offline_demo_selection"] = sorted(selected)
        if selected and sorted(selected) == st.session_state.get("offline_demo_selection"):
            saved = run_offline_demo(selected)
            render_market_result(saved[0], saved[1], widget_key="offline_demo_market")
        else:
            st.info("确认演示行业后，点击「运行市场分析」。")

    with report_tab:
        st.header("研究报告")
        if not report_tab.open:
            return
        if saved is None:
            st.info("完成演示市场分析后，可预览和下载模拟报告。")
            return
        _, _, report = saved
        if len(report.outcomes) > 1:
            report = report.for_industry(_industry_choice(report.outcomes, report.run_id))
        _render_preview(report, lambda: archive_docx(report, DEMO_ROOT / "reports"), "offline_demo_report")
