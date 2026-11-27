"""Load dated Shenwan industry classifications and Tencent adjusted stock closes."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
import json
from math import isfinite
import re
import ssl
from urllib.parse import urlencode

from src.data.m1_sources import SW_INTERMEDIATE_URL, fetch


SW_CLASS_ROOT = "https://www.swsresearch.com/swindex/pdf/SwClass2021/"
SW_CLASS_SOURCES = {
    "industry_codes.xls": SW_CLASS_ROOT + "SwClassCode_2021.xls",
    "stock_classifications.xls": SW_CLASS_ROOT + "StockClassifyUse_stock.xls",
}
STOCK_QUOTE_URL = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get"
STOCK_CODE = re.compile(r"(?:[03468]\d{5}|92\d{4})")


def read_historical_members(
    dictionary: bytes, classifications: bytes, industry: str, event_day: date,
) -> tuple[list[str], date]:
    try:
        import xlrd
    except ImportError as error:
        raise ValueError("缺少分类 Excel 解析依赖 xlrd，请更新项目依赖。") from error
    try:
        codebook = xlrd.open_workbook(file_contents=dictionary).sheet_by_index(0)
        history = xlrd.open_workbook(file_contents=classifications)
        sheet = history.sheet_by_index(0)
        if codebook.row_values(0)[:2] != ["行业代码", "一级行业名称"] or sheet.row_values(0) != [
            "股票代码", "计入日期", "行业代码", "更新日期",
        ]:
            raise ValueError("表头与申万分类文件不符。")
        industry_codes = {str(row[0]) for row in (
            codebook.row_values(i) for i in range(1, codebook.nrows)
        ) if row[1] == industry}
        if not industry_codes:
            raise ValueError("一级行业不在申万分类字典中。")

        by_stock: dict[str, tuple[float, float, str]] = {}
        revised_through = date.min
        event_serial = xlrd.xldate.xldate_from_date_tuple((event_day.year, event_day.month, event_day.day), history.datemode)
        for symbol, effective, class_code, updated in (sheet.row_values(i) for i in range(1, sheet.nrows)):
            if not STOCK_CODE.fullmatch(str(symbol)):
                continue
            revised_through = max(revised_through, xlrd.xldate_as_datetime(updated, history.datemode).date())
            if effective >= event_serial + 1:
                continue
            previous = by_stock.get(symbol)
            if previous is None or (effective, updated) > previous[:2]:
                by_stock[symbol] = (effective, updated, class_code)
            elif (effective, updated) == previous[:2] and class_code != previous[2]:
                raise ValueError(f"{symbol} 的历史行业归属存在冲突。")
    except (xlrd.XLRDError, IndexError, TypeError, ValueError, OverflowError) as error:
        raise ValueError(f"申万历史分类读取失败。{error}") from error
    if event_day > revised_through:
        raise ValueError(f"申万分类文件最新更新日为 {revised_through}，无法确认 {event_day} 的行业归属。")
    members = sorted(symbol for symbol, row in by_stock.items() if row[2] in industry_codes)
    if not members:
        raise ValueError(f"{event_day} 的申万分类中没有找到{industry}股票。")
    return members, revised_through


def _quote_symbol(code: str) -> str:
    exchange = {"0": "sz", "3": "sz", "6": "sh"}.get(code[0], "bj")
    return exchange + code


def stock_quote_url(code: str, sessions: tuple[str, ...]) -> str:
    return STOCK_QUOTE_URL + "?" + urlencode({
        "param": f"{_quote_symbol(code)},day,{sessions[0]},{sessions[-1]},{len(sessions) + 8},hfq",
    })


def read_adjusted_closes(body: bytes, code: str, sessions: tuple[str, ...]) -> dict:
    payload = json.loads(body)
    symbol = _quote_symbol(code)
    if payload.get("code") != 0:
        raise ValueError("个股行情接口返回错误。")
    series = payload.get("data", {}).get(symbol)
    if not isinstance(series, dict):
        raise ValueError("行情响应缺少所请求的股票。")
    quotes = series.get("qt", {})
    header = quotes.get(symbol, []) if isinstance(quotes, dict) else []
    name = str(header[1]).strip() if isinstance(header, list) and len(header) > 2 and header[2] == code else code
    prices = {}
    for row in series.get("hfqday", []):
        day = row[0]
        if day not in sessions:
            continue
        price = float(row[2])
        if not isfinite(price) or price <= 0:
            continue
        if day in prices and prices[day] != price:
            raise ValueError("同一交易日存在冲突的后复权收盘价。")
        prices[day] = price
    return {"name": name, "closes": prices}


def collect_stock_market(industry: str, event_day: date, sessions: tuple[str, ...]) -> tuple[dict, dict[str, bytes]]:
    context = ssl.create_default_context()
    context.verify_flags &= ~getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0)
    issuer = fetch(SW_INTERMEDIATE_URL)
    context.load_verify_locations(cadata=ssl.DER_cert_to_PEM_cert(issuer))
    files = {name: fetch(url, context) for name, url in SW_CLASS_SOURCES.items()}
    members, revised_through = read_historical_members(
        files["industry_codes.xls"], files["stock_classifications.xls"], industry, event_day,
    )

    def get_quote(code: str) -> tuple[str, bytes, dict]:
        try:
            raw = fetch(stock_quote_url(code, sessions), timeout=8, attempts=2)
            return code, raw, read_adjusted_closes(raw, code, sessions)
        except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError):
            return code, b"", {"name": code, "closes": {}}

    quotes, source_errors = {}, []
    with ThreadPoolExecutor(max_workers=8) as pool:
        for code, raw, quote in pool.map(get_quote, members):
            if raw:
                files[f"{code}.json"] = raw
            else:
                source_errors.append(code)
            quotes[code] = quote
    if not any(quote["closes"] for quote in quotes.values()):
        raise ValueError("个股接口未返回窗口内可用的后复权日线。")
    return {
        "classification_updated_through": revised_through.isoformat(),
        "quotes": quotes,
        "quote_errors": source_errors,
    }, files
