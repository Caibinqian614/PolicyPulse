"""Public sources used to prepare the single V0 M1 case."""

import json
import re
import ssl
import time
from datetime import date, timedelta
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from bs4 import BeautifulSoup


TRANSCRIPT_URL = "https://www.csrc.gov.cn/csrc/c106311/c7508374/content.shtml"
SCHEDULE_URL = "https://www.csrc.gov.cn/ningbo/c101607/c7509061/content.shtml"
HOLIDAYS_URL = "https://www.sse.com.cn/disclosure/announcement/general/c/c_20231226_5733939.shtml"
TAXONOMY_URL = "https://tushare.pro/wctapi/documents/181.md"
SW_URL = "https://www.swsresearch.com/institute-sw/api/index_publish/trend/"
BENCHMARK_URL = "https://www.csindex.com.cn/csindex-home/perf/index-perf"
SW_INTERMEDIATE_URL = (
    "https://cacerts.digicert.com/GeoTrustG2TLSCNRSA4096SHA2562022CA1.crt"
)

# Closure periods from the SSE notice within the fixed 2024-01-01 to 2024-09-25 span.
CLOSURES = (
    (date(2024, 1, 1), date(2024, 1, 1), "2024年1月1日"),
    (date(2024, 2, 9), date(2024, 2, 17), "2月9日（星期五）至2月17日"),
    (date(2024, 4, 4), date(2024, 4, 6), "4月4日（星期四）至4月6日"),
    (date(2024, 5, 1), date(2024, 5, 5), "5月1日（星期三）至5月5日"),
    (date(2024, 6, 10), date(2024, 6, 10), "6月10日（星期一）休市"),
    (date(2024, 9, 15), date(2024, 9, 17), "9月15日（星期日）至9月17日"),
)

SW_CODES = ("801780", "801790")
OPEN_TIME = "2024-09-24T09:00:00+08:00"
ANNOUNCEMENT_TIME = "2024-09-24T09:10:58+08:00"


def fetch(url: str, context: ssl.SSLContext | None = None, *, timeout: int = 20, attempts: int = 3) -> bytes:
    request = Request(url, headers={
        "User-Agent": "Mozilla/5.0",
        "Accept": "application/json, text/html, text/plain",
        "Referer": "https://www.swsresearch.com/" if url.startswith(SW_URL) else url,
    })
    for attempt in range(attempts):
        try:
            with urlopen(request, timeout=timeout, context=context) as response:
                return response.read()
        except OSError as error:
            retryable = not isinstance(error, HTTPError) or error.code in {429, 500, 502, 503, 504, 508}
            certificate_error = isinstance(getattr(error, "reason", None), ssl.SSLCertVerificationError)
            if not retryable or certificate_error or attempt == attempts - 1:
                raise OSError(f"{url} 请求失败（{error}）") from error
            time.sleep(0.8 * (attempt + 1))


def retrieve_sources(start: date, end: date) -> tuple[dict[str, bytes], dict[str, str]]:
    urls = {
        "transcript.html": TRANSCRIPT_URL,
        "schedule.html": SCHEDULE_URL,
        "holidays.html": HOLIDAYS_URL,
        "sw2021.md": TAXONOMY_URL,
        "sw_intermediate.crt": SW_INTERMEDIATE_URL,
    }
    for code in SW_CODES:
        urls[f"{code}.json"] = SW_URL + "?" + urlencode({"swindexcode": code, "period": "DAY"})

    # Supply the publisher's missing intermediate while keeping normal root
    # trust and hostname checks.
    issuer = fetch(SW_INTERMEDIATE_URL)
    sw_context = ssl.create_default_context()
    sw_context.verify_flags &= ~getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0)
    sw_context.load_verify_locations(cadata=ssl.DER_cert_to_PEM_cert(issuer))
    raw = {"sw_intermediate.crt": issuer}
    for name, url in urls.items():
        if name != "sw_intermediate.crt":
            raw[name] = fetch(url, sw_context if url.startswith(SW_URL) else None)
    first_session = trading_dates(raw["holidays.html"], start, end)[0]
    urls["000300.json"] = BENCHMARK_URL + "?" + urlencode({
        "indexCode": "000300",
        "startDate": first_session.strftime("%Y%m%d"),
        "endDate": end.strftime("%Y%m%d"),
    })
    raw["000300.json"] = fetch(urls["000300.json"])
    return raw, urls


def policy_paragraphs(body: bytes) -> list[str]:
    soup = BeautifulSoup(body, "html.parser")
    content = soup.select_one(".detail-news")
    if content is None:
        raise ValueError("证监会网页缺少政策正文容器。")
    paragraphs = [p.get_text(" ", strip=True) for p in content.find_all("p")]
    return [re.sub(r"\s+", " ", paragraph).strip() for paragraph in paragraphs if paragraph.strip()]


def policy_evidence(raw: dict[str, bytes]) -> tuple[list[str], dict[str, str]]:
    paragraphs = policy_paragraphs(raw["transcript.html"])
    schedule = policy_paragraphs(raw["schedule.html"])
    opening = next(
        (f"T{n:03d}" for n, p in enumerate(schedule, 1)
         if "2024年9月24日" in re.sub(r"\s+", "", p) and "上午9时" in p),
        None,
    )
    marker = ANNOUNCEMENT_TIME[:19].replace("T", "")
    announcement = next(
        (f"P{n:03d}" for n, p in enumerate(paragraphs, 1)
         if p.replace(" ", "") == marker and "我宣布" in " ".join(paragraphs[n:n + 4])),
        None,
    )
    if opening is None or announcement is None:
        raise ValueError("未找到开场时间或宣布政策段落的官方依据。")
    return paragraphs, {
        "conference_open_at": OPEN_TIME,
        "announcement_marker_at": ANNOUNCEMENT_TIME,
        "schedule_paragraph_id": opening,
        "announcement_marker_paragraph_id": announcement,
        "schedule_url": SCHEDULE_URL,
        "transcript_url": TRANSCRIPT_URL,
    }


def trading_dates(holiday_page: bytes, start: date, end: date) -> list[date]:
    text = re.sub(r"\s+", "", BeautifulSoup(holiday_page, "html.parser").get_text())
    if any(phrase not in text for _, _, phrase in CLOSURES):
        raise ValueError("上交所公告内容已变更，需重新核对 2024 年休市日期。")
    if not date(2024, 1, 1) <= start <= end <= date(2024, 9, 25):
        raise ValueError("日历仅覆盖 V0 M1 的 2024-01-01 至 2024-09-25。")
    return [
        day
        for offset in range((end - start).days + 1)
        if (day := start + timedelta(days=offset)).weekday() < 5
        and not any(first <= day <= last for first, last, _ in CLOSURES)
    ]


def sw_taxonomy_matches(document: bytes, code: str, name: str) -> bool:
    text = document.decode("utf-8")
    return bool(re.search(rf"{code}\.SI[\s|]+{name}[\s|]+L1\b", text))


def source_quote_rows(body: bytes, code: str, *, sw_codes: tuple[str, ...] = SW_CODES) -> list[dict]:
    payload = json.loads(body)
    if code in sw_codes:
        entries = payload.get("data")
        if not isinstance(entries, list) or not entries:
            raise ValueError(f"{code} 申万行情响应为空。")
        if any(str(row.get("swindexcode")) != code for row in entries):
            raise ValueError(f"{code} 的申万响应中含其他指数代码。")
        return entries

    entries = payload.get("data")
    if not isinstance(entries, list) or not entries:
        raise ValueError("沪深 300 的中证指数历史行情为空。")
    if any(
        str(row.get("indexCode")) != code or row.get("indexNameCn", "").replace(" ", "") != "沪深300"
        for row in entries
    ):
        raise ValueError("基准行情返回的代码或名称与沪深 300 不符。")
    return entries


def source_prices(
    body: bytes, code: str, *, sw_codes: tuple[str, ...] = SW_CODES,
) -> list[tuple[str, object]]:
    date_field, close_field = ("bargaindate", "closeindex") if code in sw_codes else ("tradeDate", "close")
    return [(row[date_field], row[close_field]) for row in source_quote_rows(body, code, sw_codes=sw_codes)]
