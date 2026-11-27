"""Shared narrative and exhibits for the web preview and Word report."""

from dataclasses import dataclass
from datetime import datetime, time
import re

from config.settings import ESTIMATION_WINDOW, MARKET_BENCHMARK
from src.market.event_study import CAR_EPSILON, MIN_OBSERVATIONS
from src.market.index_diagnostics import REFERENCE_OFFSETS
from src.report.research_report import (
    DIRECTIONS, RELATIONSHIPS, STATUS, ResearchReport, format_coefficient, format_percent, report_metadata,
)


@dataclass(frozen=True)
class Table:
    headings: tuple[str, ...]
    rows: list[tuple[str, ...]]
    widths: tuple[int, ...]
    numeric_start: int = 99


@dataclass(frozen=True)
class Charts:
    code: str
    name: str
    daily: list[dict]
    baseline_date: str | None = None

    @property
    def dates(self) -> list[str]:
        return ([self.baseline_date] if self.baseline_date else []) + [row["trade_date"] for row in self.daily]

    def values(self, key: str) -> list[float | None]:
        values = [_number(row.get(key)) for row in self.daily]
        return ([0.0 if values[0] is not None else None] if self.baseline_date else []) + values


@dataclass(frozen=True)
class Metadata:
    rows: list[tuple[str, str]]


MISSING = "缺数"
METHOD_SOURCE = ("事件研究方法参考（MacKinlay，1997）",
                 "https://www.bu.edu/econ/files/2011/01/MacKinlay-1996-Event-Studies-in-Economics-and-Finance.pdf")
APPENDIX = "附录　数据口径与复算明细"


def chart_note(charts: Charts) -> str:
    start = f"图中以 {charts.baseline_date} 收盘为基期。" if charts.baseline_date else (
        "累计收益从窗口首日前一交易日收盘起算。"
    )
    return start + "虚线标记所选交易日 T0。左图展示累计实际收益，右图展示完整窗口逐日累加的 AR。"


def _number(value) -> float | None:
    return None if value in (None, "") else float(value)


def _pct(value) -> str:
    if value in (None, ""):
        return MISSING
    return "0.0000%" if abs(float(value)) < .0000005 else format_percent(value)


def _points(value: float) -> str:
    return f"{abs(value) * 100:.2f} 个百分点"


def _dates(dates) -> str:
    if not dates:
        return MISSING
    return dates[0] if dates[0] == dates[1] else f"{dates[0]} 至 {dates[1]}"


def _marker(report: ResearchReport) -> str:
    return "参考日" if report.descriptive else "事件日"


def _time(report: ResearchReport) -> str:
    raw = report.inputs.get("event_reference_at") or report.inputs.get("published_date") or "待核实"
    timestamp = raw.replace("T", " ").replace("+08:00", "（北京时间）")
    return timestamp + (f"（{report.publication_label}）" if report.publication_label else "")


def _sentence(text: str) -> str:
    text = " ".join(text.split()).rstrip("。；;")
    return text + "。" if text else ""


def _evidence_key(ref: dict) -> tuple[str, str]:
    return ref["doc_id"], ref["paragraph_id"]


def _matching_facts(facts: list[dict], evidence: set[tuple[str, str]]) -> list[str]:
    return list(dict.fromkeys(
        fact["text"] for fact in facts if any(_evidence_key(ref) in evidence for ref in fact["evidence"])
    ))


def _direction(hypotheses: list[dict]) -> str:
    directions = {item["direction"] for item in hypotheses}
    if "mixed" in directions or {"positive", "negative"} <= directions:
        return "正负影响并存"
    ordered = list(dict.fromkeys(DIRECTIONS[item["direction"]] for item in hypotheses))
    return "、".join(ordered) or "待核实"


def _market_direction(car: float, tolerance: float) -> str:
    if abs(car) <= tolerance:
        return "接近模型预期"
    return "跑赢模型预期" if car > 0 else "跑输模型预期"


def report_title(report: ResearchReport) -> str:
    return f"{report.title}对{report.outcomes[0]['index_name']}的影响"


def report_headline(report: ResearchReport) -> str:
    main = report.outcomes[0]["main_window"]
    if main["car"] is None:
        return "主窗口异常收益待补齐"
    direction = _market_direction(main["car"], report.inputs.get("car_epsilon", CAR_EPSILON))
    prefix = "参考日观察" if report.descriptive else "主窗口"
    return f"{prefix}行业{direction}，CAR {_pct(main['car'])}"


def report_header(report: ResearchReport) -> Metadata:
    row = report.outcomes[0]
    return Metadata([
        ("研究对象", f"{row['index_name']}（{row['index_code']}）"),
        ("报告日期", f"{report.generated_at[:10]}  ·  {_marker(report)} {report.inputs['event_date']}"
         f"  ·  基准 {MARKET_BENCHMARK[0]}（{report.inputs['benchmark_code']}）"),
        *([("材料覆盖", report.material_coverage)] if report.material_coverage else []),
    ])


def summary_blocks(report: ResearchReport, row: dict):
    main = row["main_window"]
    if report.hypotheses:
        relationships = "、".join(dict.fromkeys(RELATIONSHIPS[h["relationship"]] for h in report.hypotheses))
        yield f"经营层面，人工复核识别出{relationships}传导，方向判断为{_direction(report.hypotheses)}。幅度取决于相关业务的实际兑现。"
    else:
        yield "经营层面的传导条件待核实。"
    prefix = _dates(main["dates"])
    if main["car"] is None:
        yield f"{prefix} 的主窗口 CAR 暂无法计算。{STATUS.get(row['status'], row['status'])}。"
        return
    breadth = row.get("stocks", {}).get("main", {}).get("window")
    text = (f"{prefix}，{row['index_name']}累计收益为 {_pct(main['actual'])}，"
               f"同期 {MARKET_BENCHMARK[0]} 为 {_pct(main['benchmark'])}，主窗口 CAR 为 {_pct(main['car'])}。")
    if breadth and breadth["count"]:
        text += f"在 {breadth['count']} 只有完整行情的样本股中，{breadth['up']} 只上涨、{breadth['down']} 只下跌。"
    yield text


def _policy_blocks(report: ResearchReport):
    references = [ref for item in report.hypotheses for ref in item["evidence"]]
    evidence = {_evidence_key(ref) for ref in references}
    origin = report.material_source or "归档政策材料"
    policy_source = next((label for label, url in report.sources if url == origin), origin)
    yield ("本报告采用已归档的政策原文。" if policy_source == "政策原文" else
           f"政策材料来源为{policy_source}。")
    tools = _matching_facts(report.policy_tools, evidence)
    goals = _matching_facts(report.policy_context.get("policy_objectives", []), evidence)
    if tools or goals:
        lead = "与本行业复核有关的政策要点为" if tools else "本次复核所涉政策目标为"
        yield lead + _sentence((tools or goals)[0])
    scope = []
    for key, name in (("target_entities", "适用对象"), ("conditions", "适用条件")):
        facts = _matching_facts(report.policy_context.get(key, []), evidence)
        if facts:
            scope.append(f"{name}包括" + _sentence(facts[0]))
    if scope:
        yield "".join(scope)
    if references:
        # Prefer an excerpt that can be read in full and traced back to an approved review.
        excerpt = next((ref["quote"].strip() for ref in references if len(ref["quote"].strip()) <= 110), "")
        if excerpt:
            yield f"与行业判断相关的原文为“{excerpt.rstrip('。')}”。"
    if not tools and not goals and not references:
        yield "本行业适用的政策条款和实施条件待核实。"


def _operating_blocks(report: ResearchReport):
    if not report.hypotheses:
        yield "缺少已复核的行业传导路径，目前只能观察行业市场表现。"
        return
    for item in report.hypotheses:
        relationship, direction = RELATIONSHIPS[item["relationship"]], DIRECTIONS[item["direction"]]
        yield f"复核判断为{relationship}传导，方向{direction}。" + _sentence(item["mechanism"])
        conditions = "".join(dict.fromkeys(_sentence(text) for text in item["uncertainties"]))
        if conditions:
            yield "兑现条件与不确定性。" + conditions


def _reference_blocks(report: ResearchReport, row: dict):
    yield "描述性观察。公开时点仅核实到日期，以下表现按所选参考日起算。"
    if not report.reference_runs:
        alternatives = [day for day in report.reference_dates if day != report.inputs["event_date"]]
        if alternatives:
            yield f"候选参考日{'、'.join(alternatives)}暂缺同口径对照。"
        return
    comparisons = []
    for day in report.reference_dates:
        if day == report.inputs["event_date"]:
            window, note = row["main_window"], "本次所选参考日"
        else:
            alternate = report.reference_runs.get(day)
            window = alternate["industries"].get(row["index_code"]) if alternate else None
            note = "同口径对照" if window else "缺同口径对照"
            main = row["main_window"]["car"]
            other = window.get("car") if window else None
            if None not in (main, other):
                tolerance = report.inputs.get("car_epsilon", CAR_EPSILON)
                note += "，接近零" if min(abs(main), abs(other)) <= tolerance else (
                    "，同向" if main * other > 0 else "，反向"
                )
        comparisons.append((day, _dates(window["dates"]) if window else MISSING, _pct(window.get("car") if window else None),
                            _pct(window.get("market_adjusted") if window else None), note))
    if comparisons:
        yield Table(("候选参考日", "主窗口实际日期", "主窗 CAR", "简单市场调整", "覆盖及方向判断"),
                    comparisons, (28, 42, 25, 29, 41), 2)


def _price_blocks(report: ResearchReport, row: dict):
    marker = _marker(report)
    tolerance = report.inputs.get("car_epsilon", CAR_EPSILON)
    phases = [(label.replace("事件日", marker), phase) for label, phase in row["phases"] if phase["dates"]]
    if phases:
        yield Table(
            ("阶段和交易日", "行业实际收益", "基准实际收益", "模型 AR/CAR"),
            [(f"{label}\n{_dates(phase['dates'])}", _pct(phase["actual"]), _pct(phase["benchmark"]), _pct(phase["car"]))
             for label, phase in phases],
            (63, 34, 34, 34), 1,
        )
    pre, today, tomorrow, later = [value for _, value in row["phases"]]
    events = []
    if pre["car"] is not None:
        pre_label = "，相对变动接近零" if abs(pre["car"]) <= tolerance else ""
        events.append(f"T0 前的 CAR 为 {_pct(pre['car'])}{pre_label}。")
    if today["car"] is not None:
        difference = today["car"]
        comparison = ("与模型预期接近" if abs(difference) <= tolerance else
                      f"比模型预期{'高' if difference > 0 else '低'} {_points(difference)}")
        events.append(f"{marker}行业实际收益为 {_pct(today['actual'])}，"
                      f"同期 {MARKET_BENCHMARK[0]} 为 {_pct(today['benchmark'])}，{comparison}。")
    elif today["dates"]:
        events.append(f"{marker}的 AR 缺数。")
    if tomorrow["car"] is not None:
        first, second = today["car"], tomorrow["car"]
        text = f"次日 AR 为 {_pct(second)}"
        if abs(second) <= tolerance:
            text += "，接近零"
        elif first is not None and abs(first) <= tolerance:
            text += "，较 T0 的接近零读数扩大"
        elif first and first * second > 0:
            magnitude = "收窄" if abs(second) < abs(first) else ("扩大" if abs(second) > abs(first) else "持平")
            text += f"，与 T0 同向，异常收益幅度{magnitude}"
        elif first and first * second < 0:
            text += "，相对 T0 转向"
        events.append(text + "。")
    if later["car"] is not None:
        events.append(f"T+2 至 T+{later['offsets'][1]} 累计 AR 为 {_pct(later['car'])}。")
    yield "".join(events) if events else "该窗口缺少可比较的分段异常收益。"

    main = row["main_window"]["car"]
    post = [(label, phase["car"]) for label, phase in phases
            if phase["offsets"][0] >= 0 and phase["car"] is not None]
    if post and main is not None:
        label, value = max(post, key=lambda entry: abs(entry[1]))
        if abs(value) > tolerance:
            text = f"主窗口内，{label}的异常收益绝对值最大（{_pct(value)}）。"
            if abs(main) > tolerance and all(phase_car * main >= 0 or abs(phase_car) < .0000005 for _, phase_car in post):
                text += f"该阶段贡献了约 {min(abs(value / main), 1):.0%} 的主窗口异常收益。"
            yield text


def _multiple(data: dict, name: str) -> str | None:
    ratio = data.get(name, {}).get("ratio")
    return None if ratio is None else f"{ratio:.2f} 倍"


def _liquidity_blocks(report: ResearchReport, row: dict):
    metrics = row.get("index_metrics", {})
    ratios = metrics.get("ratios", {})
    industry = ratios.get(row["index_code"], {})
    benchmark = ratios.get(report.inputs["benchmark_code"], {})
    followup = metrics.get("next_day_ratios", {}).get(row["index_code"], {})
    any_ratios = False
    for field, name in (("amount", "成交额"), ("amplitude", "日内振幅")):
        current, base, other = (_multiple(data, field) for data in (industry, benchmark, followup))
        if not any((current, base, other)):
            continue
        any_ratios = True
        ratio = industry.get(field, {}).get("ratio")
        interpretation = ("高于" if ratio > 1 else "低于") if ratio is not None and current != "1.00 倍" else "接近"
        text = f"T0 行业{name}为自身参考期中位数的 {current}，{interpretation}常态。" if current else f"T0 行业{name}缺数。"
        if base:
            text += f"同期基准为其自身中位数的 {base}。"
        if other:
            value = followup[field]["ratio"]
            other_level = "高于" if value > 1 else "低于"
            if other == "1.00 倍":
                other_level = "接近"
            text += f"次日行业为 {other}，{other_level}常态。"
        yield text
    if not any_ratios:
        yield "本次行情缺少可计算的量价倍率，市场强弱依据收盘收益和异常收益判断。"


def _stock_blocks(row: dict):
    stock = row.get("stocks")
    if not stock:
        yield "个股广度待核实。" + row.get("stock_status", "本次无可用个股行情快照。")
        return
    window = stock["main"]["window"]
    n = window["count"]
    if not n:
        yield f"历史分类匹配 {stock['total']} 只股票，主窗口缺少日线完整的样本，个股广度暂不可计算。"
        return
    broad = ("下跌覆盖多数样本" if window["down"] * 2 > n else
             "上涨覆盖多数样本" if window["up"] * 2 > n else "涨跌分化，单方向未过半")
    text = (f"历史分类匹配 {stock['total']} 只股票，主窗口 {n} 只日线完整。"
            f"{window['up']} 只上涨、{window['down']} 只下跌、{window['flat']} 只持平，{broad}。")
    if window["beat_market"] is not None:
        text += f"{window['beat_market']} 只跑赢同期市场基准。"
    if window["median"] is not None and window["mean"] is not None:
        text += f"个股收益中位数为 {_pct(window['median'])}，等权平均为 {_pct(window['mean'])}。"
    if window["iqr"] is not None:
        text += f"中间一半样本的收益跨度为 {_points(window['iqr'])}。"
    sector = row["main_window"]["actual"]
    if sector is not None and window["mean"] is not None:
        diff = sector - window["mean"]
        if abs(diff) >= 0.00005:
            text += f"行业指数比样本等权收益{'高' if diff > 0 else '低'} {_points(diff)}，指数贡献需结合成分权重判断。"
    yield text


def _market_blocks(report: ResearchReport, row: dict):
    yield "观察范围", 2
    marker = _marker(report)
    main, full = row["main_window"], row["full_window"]
    yield (
        f"公开记录 {_time(report)}。以 {report.inputs['event_date']} 为{marker}，主窗口为 {_dates(main['dates'])}，"
        f"完整窗口为 {_dates(full['dates'])}。"
    )
    if report.descriptive:
        yield from _reference_blocks(report, row)
    else:
        reference = report.inputs.get("event_reference_at") or ""
        if "T" in reference and time(9, 30) <= datetime.fromisoformat(reference).time() < time(15):
            yield "公开发生在盘中，日频 T0 收益同时包含公开前后的交易。"
    yield "价格表现与延续", 2
    yield from _price_blocks(report, row)
    yield "交易强度", 2
    yield from _liquidity_blocks(report, row)
    yield "个股广度与分化", 2
    yield from _stock_blocks(row)


def _impact_blocks(report: ResearchReport, row: dict):
    yield "市场幅度", 2
    main, full = row["main_window"], row["full_window"]
    tolerance = report.inputs.get("car_epsilon", CAR_EPSILON)
    if main["car"] is not None:
        text = f"主窗口 CAR 为 {_pct(main['car'])}，行业{_market_direction(main['car'], tolerance)}。"
        if None not in (main["actual"], main["benchmark"]):
            spread = main["actual"] - main["benchmark"]
            text += ("两条指数的累计实际收益持平。" if not spread else
                     f"行业累计实际收益比基准{'高' if spread > 0 else '低'} {_points(spread)}。")
        if main["market_adjusted"] is not None:
            text += f"按逐日行业收益减基准收益后加总，主窗口简单市场调整为 {_pct(main['market_adjusted'])}。"
            if (_market_direction(main["car"], tolerance) != _market_direction(main["market_adjusted"], tolerance)):
                text += "对强弱的判断随基准调整口径变化。"
        yield text
    else:
        yield "主窗口行情或回归条件不足，市场幅度只能按可用的逐日结果观察。"
    history = row.get("main_history")
    if history and history["percentile"] is not None:
        percentile = history["percentile"]
        location = "较低的一端" if percentile <= .1 else ("较高的一端" if percentile >= .9 else "较常见的范围")
        yield (
            f"估计期 {history['count']} 个有效的同长度窗口中，有 {history['at_or_below']} 个的"
            f"累计残差不高于本次主窗口 CAR。按这一描述性排序，本次结果处于历史{location}。"
        )
    pre = row["phases"][0][1]
    if full["car"] is not None:
        full_text = f"完整窗口 CAR {_pct(full['car'])}。"
        if main["car"] is not None and pre["car"] is not None:
            full_text += f"完整窗比主窗多计入 T0 前阶段，事前 CAR 为 {_pct(pre['car'])}。"
            if abs(pre["car"]) > abs(main["car"]):
                full_text += "事前幅度超过主窗，解读整窗时应把事前变化单独考虑。"
        yield full_text
    elif main["car"] is not None:
        yield "完整窗口存在缺数，当前幅度仅适用于主窗口。"

    yield "经营幅度与验证条件", 2
    direction = _direction(report.hypotheses)
    if report.hypotheses:
        signs = {item["direction"] for item in report.hypotheses}
        if not report.descriptive and main["car"] is not None and abs(main["car"]) > tolerance and signs in (
            {"positive"}, {"negative"},
        ):
            aligned = (main["car"] > 0) == ("positive" in signs)
            yield f"经营假设的方向为{direction}，与主窗口 CAR 的符号{'一致' if aligned else '不同'}。两项证据分别对应经营渠道和市场走势。"
    yield ("经营幅度待量化。按已复核的传导路径，核对受影响业务规模、实际执行比例及单位收入或成本变化，"
           "再与实施前同口径业务基准比较。政策的独立市场贡献需要结合同期消息和可比行业或公司检验。")


def _appendix(report: ResearchReport, row: dict):
    daily = [day for day in report.daily_rows if day["index_code"] == row["index_code"]]
    base = row.get("base_close")
    yield Charts(row["index_code"], row["index_name"], daily, base["trade_date"] if base else None)

    yield "收盘点位与逐日复算", 2
    def close(value) -> str:
        return MISSING if value in (None, "") else f"{float(value):,.2f}"

    price_rows = [
        (f"T{int(day['relative_day']):+d}", day["trade_date"], close(day.get("industry_close")),
         close(day.get("benchmark_close")), _pct(day["abnormal_return"]), _pct(day["car"]))
        for day in daily
    ]
    if base:
        price_rows.insert(0, ("基期", base["trade_date"], close(base["industry_close"]),
                              close(base["benchmark_close"]), "—", "—"))
    yield Table(("相对日", "交易日", "行业收盘", "基准收盘", "AR", "完整窗累计 CAR"),
                price_rows, (17, 27, 29, 29, 28, 35), 2)
    yield ("日收益为当日收盘除以前一交易日收盘减 1，累计实际收益按日复合。"
           "AR 为实际收益减去（α + β × 基准日收益），CAR 为逐日 AR 的和。")
    coverage = report.market_coverage
    codes = (row["index_code"], report.inputs["benchmark_code"])
    entries = [f"{code} 覆盖 {coverage[code]['observed']}/{coverage[code]['expected']} 日"
               f"（缺 {coverage[code]['expected'] - coverage[code]['observed']} 日、重复 {coverage[code]['duplicates']} 条）"
               for code in codes if code in coverage]
    if entries:
        yield "指数行情覆盖。" + "，".join(entries) + "。"
    start, end = report.inputs.get("estimation_window", ESTIMATION_WINDOW)
    yield (
        f"估计区间 {row['estimation_start']} 至 {row['estimation_end']}（T{start:+d} 至 T{end:+d}），"
        f"有效观测 {row['n_obs']}/{row.get('nominal_observations', end-start+1)}，"
        f"最低要求 {report.inputs.get('minimum_observations', MIN_OBSERVATIONS)} 组。"
        f"α {_pct(row['alpha'])}（日收益），β {format_coefficient(row['beta'])}，"
        f"R² {format_coefficient(row['r_squared'])}。"
    )
    metrics = row.get("index_metrics", {}).get("ratios", {})
    if any(item["ratio"] is not None for data in metrics.values() for item in data.values()):
        left, right = REFERENCE_OFFSETS
        observations = "，".join(
            f"{code} 成交额 {data['amount']['count']} 日、振幅 {data['amplitude']['count']} 日"
            for code, data in metrics.items()
        )
        yield (
            f"量价参照 T{left:+d} 至 T{right:+d} 各指数自身的历史中位数，有效观测为 {observations}。"
            "振幅用最高点与最低点之差除以前收盘。"
        )
    if stock := row.get("stocks"):
        yield "个股样本覆盖", 2
        yield (
            f"按历史行业分类匹配 {stock['total']} 只。主窗有效 {stock['main']['window']['count']} 只，"
            f"完整窗有效 {stock['window']['count']} 只。个股用后复权收盘价，区间指标仅统计日线完整样本。"
        )
        covered = [item for item in stock["daily"] if int(item["relative_day"]) in (0, 1)]
        if covered:
            yield "逐日记录。" + "。".join(
                f"{item['trade_date']} 有效 {item['count']} 只，"
                f"上涨 {item['up']}、下跌 {item['down']}、持平 {item['flat']}"
                for item in covered
            ) + "。"

    yield "证据与归档", 2
    metadata = dict(report_metadata(report))
    evidence = "、".join(dict.fromkeys(ref["paragraph_id"] for item in report.hypotheses for ref in item["evidence"]))
    review_id = metadata["人工复核"] or "待核实"
    material = report.material_id or metadata["案例"]
    audit = f"{material}　·　原文段号　{evidence or '待核实'}　·　人工复核　{review_id}"
    run = f"{report.run_id}　·　行情快照　{metadata['行情快照']}"
    version = metadata["版本"]
    if report.export_id:
        version += f"　·　导出编号　{report.export_id}"
    records = [("政策材料", audit), ("量化运行", run), ("版本", version)]
    if row.get("stocks"):
        records.append(("个股快照", stock["snapshot_id"]))
    if report.source_note:
        records.append(("公开依据", report.source_note))
    for day, ref in report.reference_runs.items():
        records.append(("参考日对照", f"{day} · {ref['run_id']}"))
    yield Metadata(records)


def report_sections(report: ResearchReport):
    row = report.outcomes[0]
    yield "核心判断", summary_blocks(report, row)
    yield "一、政策传递了什么信号", _policy_blocks(report)
    yield "二、政策如何传导到行业", _operating_blocks(report)
    yield "三、市场在什么时候、以什么方式反应", _market_blocks(report, row)
    yield "四、市场与经营影响各有多大", _impact_blocks(report, row)
    yield APPENDIX, _appendix(report, row)
