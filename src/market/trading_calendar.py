"""Versioned mainland equity sessions for the imported-case workspace."""

from bisect import bisect_left
from datetime import date, datetime, time, timedelta
import re

from config.settings import ESTIMATION_WINDOW, EVENT_WINDOW
from src.market.event_study import CHINA_TIME, resolve_event_date


LEGACY_CALENDAR_VERSION = "sse-sessions-2024-2026-v1"
CALENDAR_VERSION = "sse-sessions-2023-2026-v2"
LEGACY_CALENDAR_START = date(2024, 1, 1)
CALENDAR_START = date(2023, 1, 1)
CALENDAR_END = date(2026, 12, 31)
CALENDAR_SOURCES = {
    2023: "https://www.sse.com.cn/disclosure/announcement/general/c/c_20221227_5714458.shtml",
    2024: "https://www.sse.com.cn/disclosure/announcement/general/c/c_20231226_5733939.shtml",
    2025: "https://www.sse.com.cn/disclosure/announcement/general/c/c_20241223_10767108.shtml",
    2026: "https://www.sse.com.cn/disclosure/announcement/general/c/c_20251222_10802507.shtml",
}
CLOSURES = {
    2023: (
        ("01-01", "01-02"), ("01-21", "01-27"), ("04-05", "04-05"), ("04-29", "05-03"),
        ("06-22", "06-24"), ("09-29", "10-06"),
    ),
    2024: (
        ("01-01", "01-01"), ("02-09", "02-17"), ("04-04", "04-06"), ("05-01", "05-05"),
        ("06-08", "06-10"), ("09-15", "09-17"), ("10-01", "10-07"),
    ),
    2025: (
        ("01-01", "01-01"), ("01-28", "02-04"), ("04-04", "04-06"),
        ("05-01", "05-05"), ("05-31", "06-02"), ("10-01", "10-08"),
    ),
    2026: (
        ("01-01", "01-03"), ("02-15", "02-23"), ("04-04", "04-06"), ("05-01", "05-05"),
        ("06-19", "06-21"), ("09-25", "09-27"), ("10-01", "10-07"),
    ),
}
IMPORTED_WINDOWS = (EVENT_WINDOW, (-5, 5))
EVENT_PRECISIONS = {
    "time": "已核实时分",
    "before_close": "已核实 15:00 前公开",
    "after_close": "已核实 15:00 或之后公开",
    "date": "仅核实公开日期",
}


def _sessions() -> tuple[date, ...]:
    holidays = {
        year: tuple((date.fromisoformat(f"{year}-{start}"), date.fromisoformat(f"{year}-{end}"))
                    for start, end in periods)
        for year, periods in CLOSURES.items()
    }
    return tuple(
        day
        for offset in range((CALENDAR_END - CALENDAR_START).days + 1)
        if (day := CALENDAR_START + timedelta(days=offset)).weekday() < 5
        and not any(start <= day <= end for start, end in holidays[day.year])
    )


TRADING_SESSIONS = _sessions()
CALENDARS = {
    CALENDAR_VERSION: TRADING_SESSIONS,
    LEGACY_CALENDAR_VERSION: tuple(day for day in TRADING_SESSIONS if day >= LEGACY_CALENDAR_START),
}


def resolve_published_event(day: str, clock: str, precision: str, evidence: str) -> dict:
    try:
        published_day = date.fromisoformat(day.strip())
    except ValueError as error:
        raise ValueError("请填写有效的公开日期 YYYY-MM-DD。") from error
    if not CALENDAR_START <= published_day <= CALENDAR_END:
        raise ValueError(f"公开日期超出已核对的交易日历范围（{CALENDAR_START} 至 {CALENDAR_END}）。")
    if precision not in EVENT_PRECISIONS or not evidence.strip():
        raise ValueError("请登记公开信息的精度和可回查的来源或依据。")

    position = bisect_left(TRADING_SESSIONS, published_day)
    if position >= len(TRADING_SESSIONS):
        raise ValueError("交易日历尚未覆盖公开日之后的交易日。")
    session = TRADING_SESSIONS[position]
    published_at = None
    if precision == "time":
        if not re.fullmatch(r"\d{2}:\d{2}(:\d{2})?", clock.strip()):
            raise ValueError("请用 HH:MM 或 HH:MM:SS 填写已核对的北京时间。")
        stamp = datetime.combine(published_day, time.fromisoformat(clock.strip()), tzinfo=CHINA_TIME)
        published_at = stamp.isoformat(timespec="seconds")
        # The first supported civil date can be a holiday before the first session.
        if session == published_day:
            session = resolve_event_date(stamp, TRADING_SESSIONS)
        candidates = [session]
    elif session != published_day or precision == "before_close":
        candidates = [session]
    elif position + 1 >= len(TRADING_SESSIONS):
        raise ValueError("交易日历尚未覆盖公开日之后的交易日。")
    elif precision == "after_close":
        candidates = [TRADING_SESSIONS[position + 1]]
    else:
        candidates = [session, TRADING_SESSIONS[position + 1]]
    return {
        "published_date": published_day.isoformat(), "published_at": published_at, "precision": precision,
        "evidence": evidence.strip(), "calendar_version": CALENDAR_VERSION,
        "candidate_dates": [candidate.isoformat() for candidate in candidates],
        "mode": "descriptive" if len(candidates) > 1 else "standard",
        "time_confidence": "LOW" if len(candidates) > 1 else "HIGH",
    }


def publication_label(event: dict) -> str:
    day = date.fromisoformat(event["published_date"])
    if day not in TRADING_SESSIONS:
        return "休市日公开"
    if event["published_at"] is None:
        return EVENT_PRECISIONS[event["precision"]]
    clock = datetime.fromisoformat(event["published_at"]).time()
    if clock < time(9, 30):
        return "开盘前公开"
    if clock >= time(15):
        return "收盘后公开"
    if time(11, 30) <= clock < time(13):
        return "午间公开"
    return "盘中公开"


def event_date_bounds(
    window: tuple[int, int], calendar_version: str = CALENDAR_VERSION,
) -> tuple[date, date]:
    calendar = _calendar(calendar_version)
    first = 1 - min(ESTIMATION_WINDOW[0], window[0])
    last = max(ESTIMATION_WINDOW[1], window[1])
    return calendar[first], calendar[len(calendar) - last - 1]


def _calendar(calendar_version: str) -> tuple[date, ...]:
    if calendar_version not in CALENDARS:
        raise ValueError("交易日历版本未归档。")
    return CALENDARS[calendar_version]


def required_trading_dates(
    event_date: date, window: tuple[int, int], calendar_version: str = CALENDAR_VERSION,
) -> tuple[date, ...]:
    if window not in IMPORTED_WINDOWS:
        raise ValueError("请选择已配置的事件窗口 [-1,+1] 或 [-5,+5]。")
    calendar = _calendar(calendar_version)
    position = bisect_left(calendar, event_date)
    if position >= len(calendar) or calendar[position] != event_date:
        raise ValueError("事件日必须是已核对的交易日。")
    first = position + min(ESTIMATION_WINDOW[0], window[0]) - 1
    last = position + max(ESTIMATION_WINDOW[1], window[1])
    if first < 0 or last >= len(calendar):
        start, end = event_date_bounds(window, calendar_version)
        raise ValueError(f"交易日历不足以覆盖估计期、事件窗及首日前收盘。此窗口的事件日须在 {start} 至 {end}。")
    return calendar[first:last + 1]
