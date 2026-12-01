"""Market-response workspace for a reviewed imported policy."""

from datetime import date, datetime
from pathlib import Path
import sqlite3

import streamlit as st

from src.data.imported_cases import ImportedCase
from src.data.imported_market import MARKET_ROOT
from src.data.policy_case import PolicyCase
from src.data.policy_store import PolicyStore
from src.market.trading_calendar import (
    CALENDARS, CALENDAR_VERSION, EVENT_PRECISIONS, IMPORTED_WINDOWS, event_date_bounds, publication_label,
)
from src.policy.schemas import IMPORTED_INDUSTRIES
from src.services.imported_study import (
    IMPORTED_EXPORT_ROOT, find_imported_run, load_market_event, run_imported_study, save_market_event,
)
from src.services.policy_analysis import reviewed_industry_handoff
from src.ui.market_view import render_market_result


def _event_controls(imported: ImportedCase, case: PolicyCase, root: Path) -> dict | None:
    event = load_market_event(case, root)
    key = f"m8_event_{case.event_id}_{event['event_revision'] if event else 0}"
    timestamp = event["published_at"] if event else imported.published_at
    initial_time = datetime.fromisoformat(timestamp).strftime("%H:%M:%S") if timestamp else ""
    day = event["published_date"] if event else imported.published_date
    precision = event["precision"] if event else ("time" if initial_time else "date")
    evidence = event["evidence"] if event else imported.time_evidence
    methods = list(EVENT_PRECISIONS)
    with st.expander("核对公开时间", expanded=event is None):
        with st.form(key):
            left, right = st.columns(2)
            with left:
                entered_day = st.text_input("核对后的公开日期", day, placeholder="YYYY-MM-DD")
                method = st.selectbox("公开时间精度", methods, index=methods.index(precision),
                                      format_func=EVENT_PRECISIONS.__getitem__)
            with right:
                clock = st.text_input("北京时间（仅已核实时分时填写）", initial_time, placeholder="HH:MM")
                entered_evidence = st.text_area("公开时间依据", evidence, max_chars=1000)
            submitted = st.form_submit_button("保存事件日依据", type="primary")
        if submitted:
            try:
                event = save_market_event(case, entered_day, clock, method, entered_evidence, root)
            except (OSError, sqlite3.Error, ValueError) as error:
                st.error(f"公开时间依据未保存。{error}")
            else:
                st.session_state[f"m8_event_saved_{case.event_id}"] = True
                st.rerun()

    if st.session_state.pop(f"m8_event_saved_{case.event_id}", False):
        st.success("事件日依据已保存。")
    if event and event["calendar_version"] not in CALENDARS:
        st.info("交易日历已更新，请重新保存事件日依据。")
        return None
    return event


def render_imported_market(
    store: PolicyStore, imported: ImportedCase, case: PolicyCase, analysis: dict | None,
    root: Path = MARKET_ROOT, output: Path = IMPORTED_EXPORT_ROOT,
) -> tuple[Path, dict] | None:
    st.header("市场反应")
    st.caption("沪深 300 基准 · 估计窗口 [-120,-21] · 按交易日计算")
    try:
        event = _event_controls(imported, case, root)
    except (OSError, sqlite3.Error, ValueError):
        st.error("无法读取本案例的事件日记录。请检查本地事件日数据库。")
        return None
    calendar_version = event["calendar_version"] if event else CALENDAR_VERSION
    ranges = {window: event_date_bounds(window, calendar_version) for window in IMPORTED_WINDOWS}
    st.caption("可运行事件日（含估计期及完整事件窗） · " + " · ".join(
        f"[{window[0]:+d},{window[1]:+d}] {left} 至 {right}" for window, (left, right) in ranges.items()
    ))
    if event is None:
        st.info("核对并保存公开时间依据后，可确定候选事件日。政策正文与行业解读可继续查看。")
        return None
    st.text(f"已核对的公开日期  {event['published_date']} · {publication_label(event)}")
    if event["published_at"]:
        st.text(f"公开时点  {event['published_at']}")
    descriptive = event["mode"] == "descriptive"
    if descriptive:
        st.info("已知公开日期，收盘边界待核实。可分别查看两个参考日的描述性结果。")
    else:
        st.text(f"事件日  {event['candidate_dates'][0]}")
    if analysis is None:
        st.info("请在「政策识别与复核」确认至少一条行业假设。")
        return None
    try:
        available = reviewed_industry_handoff(analysis, case)
    except ValueError:
        st.info("至少确认一条行业假设后，可以运行市场分析。")
        return None

    revision = f"{case.event_id}_{event['event_revision']}"
    reference = event["candidate_dates"][0]
    if descriptive:
        reference = st.selectbox("参考交易日", event["candidate_dates"], key=f"m8_reference_{revision}")
    window = st.selectbox(
        "事件窗口", IMPORTED_WINDOWS, format_func=lambda item: f"[{item[0]:+d},{item[1]:+d}]",
        key=f"m8_window_{revision}",
    )
    left, right = ranges[window]
    covered = left <= date.fromisoformat(reference) <= right
    if not covered:
        st.warning(f"参考日 {reference} 超出所选窗口的交易日历覆盖范围。可切换窗口或核对公开时间。")
        if calendar_version != CALENDAR_VERSION:
            st.caption("本事件日依据使用旧版日历。重新保存依据可采用当前版本。")
    codes = available["industry_codes"]
    selected = st.multiselect(
        "纳入本次运行的已确认行业", codes, default=codes,
        format_func=lambda code: f"{IMPORTED_INDUSTRIES[code]} {code}",
        key=f"m8_codes_{revision}_{'_'.join(codes)}",
    )
    refresh = st.checkbox(
        "重新获取行情", key=f"m8_refresh_{revision}",
        help="新取行情影响事件窗口计算时，系统会优先复用可计算性更好的历史快照。",
    )
    run = st.button("运行市场分析", key=f"m8_run_{revision}", disabled=not selected or not covered, type="primary")
    if not selected or not covered:
        return None
    try:
        handoff = reviewed_industry_handoff(analysis, case, selected)
        if run:
            with st.spinner("正在校验日线并计算市场反应…"):
                saved = run_imported_study(
                    store, case, reference, window, selected, root, output,
                    refresh=refresh, on_market_fallback=st.warning,
                )
        else:
            saved = find_imported_run(handoff, event, reference, window, output)
        if saved is None:
            st.info("当前事件日、复核和窗口组合还没有运行结果。")
            return None
        folder, result = saved
        with st.expander("行情覆盖与来源"):
            coverage = result["inputs"]["coverage"]
            errors = result["inputs"]["source_errors"]
            st.table([
                {
                    "序列": f"{IMPORTED_INDUSTRIES.get(code, '沪深 300')} {code}",
                    "有效日线": f"{entry['observed']}/{entry['expected']}",
                    "相同重复记录": entry["duplicates"],
                    "取数结果": errors.get(code, "已归档"),
                }
                for code, entry in coverage.items()
            ])
            for code, url in result["inputs"]["quote_sources"].items():
                label = "中证指数" if code == "000300" else "申万宏源研究"
                st.link_button(f"{label} · {code}", url)
            for code, item in result["inputs"].get("quote_supplements", {}).items():
                st.caption(f"{IMPORTED_INDUSTRIES[code]} · 申万历史报表补齐 {len(item['dates'])} 个交易日")
                for num, url in enumerate(item["sources"].values(), start=1):
                    st.link_button(f"查看补取行情 · {code} · {num}", url)
            for year, url in result["inputs"]["calendar_sources"].items():
                st.link_button(f"上交所 {year} 年休市安排", url)
        if result["status"] != "complete" and len(result["industries"]) > 1:
            ready = sum(row["status"] == "complete" for row in result["industries"])
            st.warning(f"{ready} / {len(result['industries'])} 个行业已算出完整窗口 CAR。可切换行业查看明细。")
        render_market_result(folder, result, market_root=root)
        return saved
    except (OSError, RuntimeError, sqlite3.Error, ValueError, KeyError) as error:
        st.error(f"市场分析暂不可用。{error}")
        return None
