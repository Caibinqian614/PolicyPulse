"""Render market breadth and stock-level returns for the selected industry."""

from pathlib import Path

import plotly.graph_objects as go
import streamlit as st

from src.services.stock_study import read_stock_study, run_stock_study


def _percent(value: float | None) -> str:
    return "—" if value is None else f"{value:+.2%}"


def _share(count: int | None, total: int) -> str:
    return "—" if count is None or total == 0 else f"{count / total:.2%}（{count}/{total}）"


def render_stock_metrics(result: dict, code: str, daily: list[dict], root: Path, key: str) -> None:
    st.subheader("个股层指标")
    try:
        stock = read_stock_study(result, code, daily, root)
    except (OSError, ValueError, KeyError, TypeError) as error:
        st.warning(f"个股快照暂不可用。{error}")
        stock = None
    if stock is None:
        st.caption("按事件日的申万行业归属选股，获取个股后复权日线后可查看涨跌分布。")
    label = "获取个股数据" if stock is None else "更新个股数据"
    if st.button(label, key=f"{key}_stock_{result['run_id']}_{code}"):
        try:
            with st.spinner("正在核对事件日行业归属并获取个股日线…", show_time=True):
                run_stock_study(result, code, daily, root)
        except (OSError, ValueError, KeyError, TypeError) as error:
            st.error(f"本次个股数据未能载入。{error}")
        else:
            st.rerun()
    if stock is not None:
        _render_diagnostics(stock, key=f"{key}_{result['run_id']}_{code}")


def _render_diagnostics(stock: dict, key: str) -> None:
    window, total = stock["window"], stock["total"]
    valid = window["count"]
    columns = st.columns(4)
    columns[0].metric("窗口上涨占比", _share(window["up"], valid))
    columns[1].metric("窗口个股收益中位数", _percent(window["median"]))
    columns[2].metric("窗口个股等权平均收益", _percent(window["mean"]))
    columns[3].metric("窗口收益四分位差", "—" if window["iqr"] is None else f"{100 * window['iqr']:.2f} 个百分点")
    st.caption(
        f"历史分类匹配 {total} 只 · 窗口有效 {valid} 只 · "
        f"上涨 {window['up']}、下跌 {window['down']}、持平 {window['flat']} 只 · 日线不齐 {total - valid} 只"
    )
    st.table([
        {"对照": name, "对照窗口收益": _percent(window[f"{field}_return"]),
         "跑赢的个股占比": _share(window[f"beat_{field}"], valid)}
        for field, name in (("market", "沪深 300"), ("industry", "所选行业指数"))
    ])

    st.markdown("**逐日个股涨跌分布**")
    fig = go.Figure()
    dates = [f"{row['trade_date'][5:]} ({int(row['relative_day']):+d})" for row in stock["daily"]]
    for field, label, color in (
        ("up", "上涨", "#B95336"), ("down", "下跌", "#176B72"),
        ("flat", "持平", "#64748B"), ("missing", "缺数", "#CBD5E1"),
    ):
        counts = [total - row["count"] if field == "missing" else row[field] for row in stock["daily"]]
        fig.add_bar(name=label, x=dates, y=counts, marker_color=color, hovertemplate="%{y} 只")
    fig.update_layout(
        barmode="stack", height=260, margin={"l": 10, "r": 10, "t": 15, "b": 10},
        yaxis_title="股票数", legend={"orientation": "h", "y": 1.13}, hovermode="x unified",
    )
    st.plotly_chart(fig, key=f"{key}_stock_breadth")
    with st.expander("个股窗口涨跌排名与每日收益"):
        event_columns = [f"T{int(row['relative_day']):+d}" if int(row["relative_day"]) else "T0" for row in stock["daily"]]
        st.dataframe(
            [{"证券代码": item["code"], "证券简称": item["name"], "窗口收益": item["window_return"],
              **dict(zip(event_columns, item["daily"]))} for item in stock["stocks"]],
            hide_index=True,
            column_config={column: st.column_config.NumberColumn(format="percent")
                           for column in ("窗口收益", *event_columns)},
        )
    with st.expander("个股数据来源与计算口径"):
        st.caption(
            f"个股快照 {stock['snapshot_id']} · 申万分类表最近更新 {stock['classification_updated_through']}"
            f" · 接口读取失败 {len(stock['quote_errors'])} 只"
        )
        st.caption(
            "个股日收益取当日与前一交易日后复权收盘价之比减 1。窗口收益使用窗口结束日与窗口首日前一交易日收盘价。"
            "窗口统计要求全窗交易日及首日前的收盘价齐全。历史分类表保留历史证券记录，"
            "停牌、退市或行情缺口均可能影响日线覆盖。"
            "四分位差为第 75 分位数与第 25 分位数之差。股票简称取行情源返回。"
        )
        st.link_button("申万 2021 版个股分类历史", stock["sources"]["stock_classifications.xls"])
        st.link_button("申万 2021 版行业代码表", stock["sources"]["industry_codes.xls"])
        st.caption("个股日线来自腾讯证券。")
