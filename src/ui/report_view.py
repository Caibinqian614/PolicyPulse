"""Preview and download the research report for the current reviewed run."""

from pathlib import Path

import streamlit as st

from src.data.policy_case import PolicyCase
from src.report.research_report import LIMITATION, build_research_report, evidence_tags, format_percent
from src.report.word_report import render_docx


DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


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

    st.subheader(report.title)
    st.caption(report.scope)
    st.write(report.overview)
    st.table([
        {
            "行业": f"{row['index_name']} {row['index_code']}",
            "有效估计观测": row["n_obs"],
            "事件日 AR": format_percent(row["event_ar"]),
            "窗口 CAR": format_percent(row["car"]),
            "窗口实际收益": format_percent(row["window_actual_return"]),
        }
        for row in report.outcomes
    ])
    st.caption(f"运行 {report.run_id} · 行情 {report.inputs['snapshot_id']} · 政策分析 {report.inputs['policy_analysis_id']}")
    with st.expander("已复核假设与原文定位"):
        for item in report.hypotheses:
            st.text(f"{item['industry_name']} {item['industry_code']} · {item['hypothesis_id']}")
            st.text(item["mechanism"])
            st.caption(f"段落 {evidence_tags(item)} · 复核 {item['review_id']}")
    st.caption(LIMITATION)
    st.download_button(
        "下载研究报告（DOCX）", data=document, file_name=report.file_name,
        mime=DOCX_MIME, key=f"v0_report_{report.run_id}", on_click="ignore", type="primary",
    )
