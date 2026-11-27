"""Display event-study results for the current reviewed industry selection."""

from pathlib import Path

import plotly.graph_objects as go
import streamlit as st

from config.settings import ESTIMATION_WINDOW, EVENT_WINDOW, MARKET_BENCHMARK
from src.data.policy_case import PolicyCase
from src.data.policy_store import PolicyStore
from src.market.index_diagnostics import REFERENCE_OFFSETS
from src.policy.schemas import INDUSTRIES
from src.services.imported_study import load_index_diagnostics
from src.services.policy_analysis import reviewed_industry_handoff
from src.services.research_workspace import find_reviewed_result, read_daily_rows, run_reviewed_study
from src.ui.stock_view import render_stock_metrics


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


def render_market_result(
    folder: Path, result: dict, *, widget_key: str = "m4", market_root: Path | None = None,
) -> None:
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
    if summary["status"] == "incomplete_window":
        missing = "、".join(summary["missing_event_dates"])
        st.warning(
            f"{summary['index_name']}在 {missing} 缺少可计算的行业或基准日收益。"
            "计算需要当日和前一交易日的收盘点位。窗口 CAR 留空。"
        )
    elif summary["status"] == "insufficient_observations":
        st.warning(f"{summary['index_name']}有 {summary['n_obs']} 个有效估计观测，"
                   f"拟合需要至少 {inputs['minimum_observations']} 个。")
    elif summary["status"] != COMPLETE:
        meaning = {
            "rank_deficient": "市场模型不满秩",
            "nonfinite_fit": "回归参数不可用",
        }.get(summary["status"], summary["status"])
        st.warning(f"{summary['index_name']} · {meaning}。")
    metrics = st.columns(3)
    event_day = next(row for row in daily if row["relative_day"] == "0")
    metrics[0].metric("有效估计观测", summary["n_obs"])
    metrics[1].metric("事件日 AR", _percent(event_day["abnormal_return"]))
    metrics[2].metric("窗口 CAR", _percent(summary["car"]))

    if market_root is not None:
        _render_index_diagnostics(inputs, summary, daily, market_root)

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

    if market_root is not None:
        render_stock_metrics(result, code, daily, market_root, widget_key)


def _render_index_diagnostics(inputs: dict, summary: dict, daily: list[dict], market_root: Path) -> None:
    st.subheader("指数层指标")
    try:
        diagnostics = load_index_diagnostics(inputs, summary, daily, market_root)
    except (OSError, ValueError, KeyError, TypeError) as error:
        st.warning(f"指数层指标暂不可用。{error}")
        return

    history = diagnostics["historical"]
    ratios_by_code = diagnostics["ratios"]
    sector = ratios_by_code[summary["index_code"]]
    columns = st.columns(3)
    percentile = history["percentile"]
    columns[0].metric("同长度历史分位", "—" if percentile is None else f"{percentile:.2%}")
    columns[1].metric("事件日成交额倍率", _multiple(sector["amount"]["ratio"]))
    columns[2].metric("事件日振幅倍率", _multiple(sector["amplitude"]["ratio"]))
    event_start, event_end = inputs["event_window"]
    width = event_end - event_start + 1
    if percentile is not None:
        st.caption(f"估计期有 {history['count']} 个连续 {width} 日窗口，其中 {history['at_or_below']} 个的 CAR 不高于本次。")
    else:
        st.caption("计算历史分位需要完整的窗口 CAR、有效回归参数和同长度的连续历史收益。")

    status = {"complete": "已计算", "incomplete": "缺少日 AR", "outside_window": "需更宽窗口"}
    st.table([
        {"阶段": row["label"], "相对交易日": f"[{row['window'][0]:+d}, {row['window'][1]:+d}]",
         "分段 CAR": _percent(row["car"]), "状态": status[row["status"]]}
        for row in diagnostics["segments"]
    ])

    with st.expander("指标口径与基准对照"):
        start, end = REFERENCE_OFFSETS
        st.caption(
            f"倍率为事件日数值除以 [{start:+d}, {end:+d}] 交易日的有效样本中位数。"
            "振幅为（当日最高点位 − 最低点位）÷ 前一交易日收盘点位。缺少行情或中位数为零时，倍率留空。"
        )
        st.caption("分段 CAR 为区间内日 AR 之和。同长度历史分位使用估计期内逐日滑动的完整窗口，作为描述性参照。")
        names = {summary["index_code"]: summary["index_name"], inputs["benchmark_code"]: MARKET_BENCHMARK[0]}
        rows = []
        for code, ratios in ratios_by_code.items():
            amplitude = ratios["amplitude"]["current"]
            rows.append({
                "指数": names[code],
                "成交额倍率": _multiple(ratios["amount"]["ratio"]),
                "成交额参考天数": ratios["amount"]["count"],
                "事件日振幅": "—" if amplitude is None else f"{amplitude:.2%}",
                "振幅倍率": _multiple(ratios["amplitude"]["ratio"]),
                "振幅参考天数": ratios["amplitude"]["count"],
            })
        st.table(rows)


def _multiple(value: float | None) -> str:
    return "—" if value is None else f"{value:.2f} 倍"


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
