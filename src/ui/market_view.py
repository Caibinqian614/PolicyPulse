"""Display event-study results for the current reviewed industry selection."""

from pathlib import Path

import plotly.graph_objects as go
import streamlit as st

from config.settings import ESTIMATION_WINDOW, EVENT_WINDOW, MARKET_BENCHMARK
from src.data.policy_case import PolicyCase
from src.data.policy_store import PolicyStore
from src.policy.schemas import INDUSTRIES
from src.services.policy_analysis import reviewed_industry_handoff
from src.services.research_workspace import find_reviewed_result, read_daily_rows, run_reviewed_study


PRIMARY = "#176B72"
BENCHMARK = "#64748B"
NEGATIVE = "#B95336"
COMPLETE = "complete"
WINDOW_LABEL = f"[{EVENT_WINDOW[0]:+d}, {EVENT_WINDOW[1]:+d}]"
ESTIMATION_LABEL = f"[{ESTIMATION_WINDOW[0]}, {ESTIMATION_WINDOW[1]}]"


def render_market(
    store: PolicyStore, case: PolicyCase, analysis: dict | None, output_root: Path,
) -> tuple[Path, dict] | None:
    st.header("市场反应")
    st.caption(f"基准 {MARKET_BENCHMARK[0]} · 估计窗口 {ESTIMATION_LABEL} · 事件窗口 {WINDOW_LABEL}")
    if analysis is None:
        st.info("完成政策识别后，可在复核区确认行业。")
        return
    approved = sorted({
        item["effective"]["industry_code"]
        for item in analysis["hypotheses"]
        if item["review_status"] in {"approved", "edited"}
    })
    if not approved:
        st.info("至少确认一个行业假设后，即可运行市场分析。")
        return

    selected = st.multiselect(
        "纳入本次运行的已确认行业", approved, default=approved,
        format_func=lambda code: f"{INDUSTRIES[code]} {code}",
        key=f"m4_industries_{analysis['analysis_id']}_{'_'.join(approved)}",
    )
    run_clicked = st.button("运行市场分析", key="m4_run_study", disabled=not selected, type="primary")
    if not selected:
        return
    try:
        handoff = reviewed_industry_handoff(analysis, case, selected)
        if run_clicked:
            with st.spinner("正在从 M1 快照计算市场反应…"):
                saved = run_reviewed_study(store, case, analysis["analysis_id"], selected, output_root)
        else:
            saved = find_reviewed_result(handoff, output_root)
        if saved is None:
            st.info("当前行业与复核版本还没有运行结果。")
            return
        folder, result = saved
        render_market_result(folder, result)
        return folder, result
    except (OSError, RuntimeError, ValueError, KeyError) as error:
        st.error(f"市场分析未能载入。{error}")


def render_market_result(folder: Path, result: dict, *, widget_key: str = "m4") -> None:
    inputs = result["inputs"]
    summaries = {entry["index_code"]: entry for entry in result["industries"]}
    code = st.selectbox(
        "查看行业", list(summaries),
        format_func=lambda code: f"{summaries[code]['index_name']} {code}",
        key=f"{widget_key}_view_industry_{result['run_id']}",
    )
    summary = summaries[code]
    daily = read_daily_rows(folder, result, code)
    st.caption(
        f"事件日 {inputs['event_date']} · 运行 {result['run_id']} · "
        f"快照 {inputs['snapshot_id']} · 复核记录 {', '.join(map(str, inputs['policy_review_ids']))}"
    )
    if summary["status"] != COMPLETE:
        meaning = {
            "insufficient_observations": "有效估计样本不足",
            "rank_deficient": "市场模型不满秩",
            "nonfinite_fit": "回归参数不可用",
            "incomplete_window": "事件窗口存在缺数",
        }.get(summary["status"], summary["status"])
        st.warning(f"{summary['index_name']} · {meaning}。")
    metrics = st.columns(3)
    event_day = next(row for row in daily if row["relative_day"] == "0")
    metrics[0].metric("有效估计观测", summary["n_obs"])
    metrics[1].metric("事件日 AR", _percent(event_day["abnormal_return"]))
    metrics[2].metric("窗口 CAR", _percent(summary["car"]))

    st.subheader("累计实际收益")
    st.plotly_chart(_returns_chart(daily, summary["index_name"]), key=f"{widget_key}_returns_{code}")
    left, right = st.columns(2)
    with left:
        st.subheader("每日异常收益（AR）")
        st.plotly_chart(_ar_chart(daily), key=f"{widget_key}_ar_{code}")
    with right:
        st.subheader("累计异常收益（CAR）")
        st.plotly_chart(_car_chart(daily), key=f"{widget_key}_car_{code}")

    with st.expander("逐日结果与回归参数"):
        alpha, beta, r2 = (summary[name] for name in ("alpha", "beta", "r_squared"))
        st.caption(
            f"估计日期 {summary['estimation_start']} 至 {summary['estimation_end']}"
            f" · α {_decimal(alpha)} · β {_decimal(beta)} · R² {_decimal(r2)}"
        )
        st.table([
            {
                "交易日": day["trade_date"], "相对日": day["relative_day"],
                "行业实际收益": _percent(day["actual_return"]), "基准收益": _percent(day["benchmark_return"]),
                "模型预期收益": _percent(day["expected_return"]), "AR": _percent(day["abnormal_return"]),
                "CAR": _percent(day["car"]),
            }
            for day in daily
        ])


def _number(value: str) -> float | None:
    return None if value == "" else float(value)


def _percent(value: str | float | None) -> str:
    return "—" if value is None or value == "" else f"{float(value):+.2%}"


def _decimal(value: float | None) -> str:
    return "—" if value is None else f"{value:.6f}"


def _layout(fig: go.Figure, daily: list[dict]) -> go.Figure:
    offsets = [int(row["relative_day"]) for row in daily]
    fig.update_layout(
        height=290, margin={"l": 12, "r": 12, "t": 18, "b": 10},
        hovermode="x unified",
        legend={"orientation": "h", "y": 1.13, "x": 0},
    )
    fig.update_xaxes(
        tickmode="array", tickvals=offsets,
        ticktext=[f"{row['trade_date'][5:]} ({offset:+d})" for row, offset in zip(daily, offsets)],
    )
    fig.update_yaxes(tickformat=".1%", zeroline=True)
    fig.add_vline(x=0, line_dash="dot", line_color=BENCHMARK, line_width=1)
    return fig


def _returns_chart(daily: list[dict], name: str) -> go.Figure:
    fig = go.Figure()
    offsets = [int(row["relative_day"]) for row in daily]
    for field, label, color in (
        ("cumulative_actual_return", name, PRIMARY),
        ("cumulative_benchmark_return", MARKET_BENCHMARK[0], BENCHMARK),
    ):
        fig.add_scatter(
            x=offsets, y=[_number(row[field]) for row in daily], name=label,
            mode="lines+markers", line={"color": color, "width": 3},
            connectgaps=False, hovertemplate="%{y:.2%}",
        )
    return _layout(fig, daily)


def _ar_chart(daily: list[dict]) -> go.Figure:
    values = [_number(row["abnormal_return"]) for row in daily]
    fig = go.Figure(go.Bar(
        x=[int(row["relative_day"]) for row in daily], y=values,
        marker_color=[NEGATIVE if value is not None and value < 0 else PRIMARY for value in values],
        hovertemplate="%{y:.2%}", showlegend=False,
    ))
    return _layout(fig, daily)


def _car_chart(daily: list[dict]) -> go.Figure:
    fig = go.Figure(go.Scatter(
        x=[int(row["relative_day"]) for row in daily], y=[_number(row["car"]) for row in daily],
        mode="lines+markers", line={"color": PRIMARY, "width": 3},
        connectgaps=False, hovertemplate="%{y:.2%}", showlegend=False,
    ))
    return _layout(fig, daily)
