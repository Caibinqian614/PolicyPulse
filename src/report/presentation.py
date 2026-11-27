"""Shared report tables, conclusions and evidence for the web and Word."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
import re

from config.settings import ESTIMATION_WINDOW, MARKET_BENCHMARK
from src.market.event_study import CAR_EPSILON, MIN_OBSERVATIONS
from src.market.index_diagnostics import REFERENCE_OFFSETS
from src.report.research_report import (
    DIRECTIONS, RELATIONSHIPS, STATUS, ResearchReport, evidence_tags, format_coefficient, format_percent,
    report_metadata,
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
    breadth: list[dict] | None
    members: int = 0

    @property
    def closures(self) -> list[str]:
        dates = [date.fromisoformat(row["trade_date"]) for row in self.daily]
        return [
            f"{before + timedelta(days=1)} 至 {after - timedelta(days=1)}"
            if (after - before).days > 2 else f"{before + timedelta(days=1)}"
            for before, after in zip(dates, dates[1:]) if (after - before).days > 1
        ]


@dataclass(frozen=True)
class Metadata:
    rows: list[tuple[str, str]]


MISSING = "缺数"
OUTSIDE = "当前窗口未覆盖"
METHOD_SOURCE = ("事件研究方法参考（MacKinlay，1997）",
                 "https://www.bu.edu/econ/files/2011/01/MacKinlay-1996-Event-Studies-in-Economics-and-Finance.pdf")


def chart_notes(charts: Charts) -> list[str]:
    return [
        "图 1　累计实际收益从窗口首日前一交易日收盘起算。CAR 为逐日 AR 的和。",
        "图 2　虚线标记 T0，左侧为事前阶段，右侧为后续阶段。AR 以沪深 300 为基准，用市场模型估计预期收益。"
        + ("图中跨休市区间 " + "、".join(charts.closures) + "。" if charts.closures else ""),
        *(["图 3　上涨、下跌和持平合计为有效家数。缺数为历史匹配样本减有效家数。"] if charts.breadth else []),
    ]


def _label(row: dict) -> str:
    return f"{row['index_name']}（{row['index_code']}）"


def _pct(value) -> str:
    return MISSING if value in (None, "") else format_percent(value)


def _share(count: int | None, total: int) -> str:
    return MISSING if count is None or not total else f"{count / total:.2%}（{count}/{total}）"


def _dates(dates) -> str:
    if not dates:
        return OUTSIDE
    return dates[0] if dates[0] == dates[1] else f"{dates[0]} 至 {dates[1]}"


def _range(window: dict) -> str:
    if not window["dates"]:
        return OUTSIDE
    left, right = window["offsets"]
    return f"[{left:+d},{right:+d}]\n{_dates(window['dates'])}"


def _phase_result(row: dict, marker: str) -> str:
    phases = [(label, phase["car"]) for label, phase in row["phases"] if phase["car"] is not None]
    if not phases:
        return "分段 AR/CAR 缺数。"
    label, value = max(phases, key=lambda entry: abs(entry[1]))
    label = label.replace("事件日", marker)
    largest = f"按异常收益绝对值比较，变化最大的一段是{label}（{_pct(value)}）。"
    today, next_day = row["phases"][1][1]["car"], row["phases"][2][1]["car"]
    if None not in (today, next_day) and today * next_day != 0:
        largest += "随后首日异常收益与 T0 " + ("同向。" if today * next_day > 0 else "反向。")
    pre = row["phases"][0][1]["car"]
    if None not in (row["car"], row["main_window"]["car"], pre):
        largest += f"完整窗 CAR 与主窗相差 {_points(pre)}，来自 T0 之前的分段。"
    return largest


def _marker(report: ResearchReport) -> str:
    return "参考日" if report.descriptive else "事件日"


def _time(report: ResearchReport) -> str:
    raw = report.inputs.get("event_reference_at") or report.inputs.get("published_date") or "待核实"
    if "T" in raw:
        raw = raw.replace("T", " ").replace("+08:00", "（北京时间）")
    return raw + (f" · {report.publication_label}" if report.publication_label else "")


def report_title(report: ResearchReport) -> str:
    return f"{report.title}对{report.outcomes[0]['index_name']}的影响"


def _key_observation(row: dict) -> tuple[str, str, str]:
    main = row["main_window"]["car"]
    pre = row["phases"][0][1]["car"]
    today, next_day = row["phases"][1][1]["car"], row["phases"][2][1]["car"]
    if None not in (pre, main) and abs(pre) > abs(main):
        return "T0 前 CAR", _pct(pre), "事前阶段的超额变化大于主窗口，完整窗口应结合事前波动阅读。"
    if None not in (today, next_day) and today * next_day < 0:
        return "随后首日 AR", _pct(next_day), "随后首日异常收益与事件日相反。"
    values = row.get("index_metrics", {}).get("ratios", {}).get(row["index_code"], {})
    multiples = [(values[key]["ratio"], name) for key, name in (("amount", "成交额倍率"), ("amplitude", "振幅倍率"))
                 if key in values and values[key]["ratio"] is not None]
    if multiples and max(multiples)[0] > 1:
        value, name = max(multiples)
        return name, f"{value:.2f} 倍", "高于该指数自身的历史中位数。"
    if main is not None:
        return "主窗口实际收益", _pct(row["main_window"]["actual"]), "结合基准实际收益与 CAR 查看窗口走势。"
    return "市场观察覆盖", STATUS.get(row["status"], row["status"]), "主窗 CAR 所需的日线或模型数据待补齐。"


def report_headline(report: ResearchReport) -> str:
    row = report.outcomes[0]
    label, value, _ = _key_observation(row)
    hypotheses = _hypothesis(row, report)
    channel = "传导条件待核实"
    if hypotheses:
        clauses = re.split("[。；，]", hypotheses[0]["mechanism"], maxsplit=1)
        channel = clauses[0].strip() or f"复核传导方向{_direction(hypotheses)}"
    return f"{channel} · {label} {value} · 经营幅度待量化"


def report_header(report: ResearchReport) -> Metadata:
    row = report.outcomes[0]
    marker = _marker(report)
    return Metadata([
        ("研究对象", f"申万一级行业 · {_label(row)}"),
        ("政策材料", f"{report.title} · 出处 {report.material_source or '待核实'} · 发文机关及文号待核实"),
        *([("正文覆盖", report.material_coverage)] if report.material_coverage else []),
        ("时间口径", f"{_time(report)} · {marker} {report.inputs['event_date']} · 生效或实施日期待核实"),
        ("行情范围", f"主窗 {_dates(row['main_window']['dates'])} · 完整窗 {_dates(row['full_window']['dates'])}"
         f" · {MARKET_BENCHMARK[0]}（{report.inputs['benchmark_code']}）"),
        ("数据时点", f"行情截止 {report.event_window[1]} · 报告日期 {report.generated_at[:10]}"),
    ])


def _hypothesis(row: dict, report: ResearchReport) -> list[dict]:
    return [h for h in report.hypotheses if h["industry_code"] == row["index_code"]]


def _direction(hypotheses: list[dict]) -> str:
    return "、".join(dict.fromkeys(DIRECTIONS[item["direction"]] for item in hypotheses)) or "待核实"


def _points(number: float) -> str:
    return f"{number * 100:+.4f} 个百分点"


def _excerpt(text: str, limit: int) -> str:
    text = text.rstrip("。")
    if len(text) <= limit:
        return text
    breaks = list(re.finditer("[。；，]", text[:limit]))
    if breaks and breaks[-1].start() >= limit // 2:
        return text[:breaks[-1].start()] + "…"
    return text[:limit] + "…"


def summary_blocks(report: ResearchReport, row: dict):
    marker, main = _marker(report), row["main_window"]
    hypotheses = _hypothesis(row, report)
    if hypotheses:
        item = hypotheses[0]
        yield (f"行业层面　复核认为可能产生{RELATIONSHIPS[item['relationship']]}影响，方向为{_direction(hypotheses)}。"
               f"{_excerpt(item['mechanism'], 120)}（{evidence_tags(item, report.pages)}）。"
               f"关键条件为{_excerpt(_uncertainties(item), 55)}。")
    else:
        yield "行业传导待核实。"
    pre = row["phases"][0][1]["car"]
    if main["car"] is not None:
        yield (f"市场层面　{_dates(main['dates'])}，行业实际收益 {_pct(main['actual'])}，"
               f"基准实际收益 {_pct(main['benchmark'])}，主窗口 CAR {_pct(main['car'])}。"
               + (f"完整窗口 CAR {_pct(row['car'])}，{marker}前贡献 {_points(pre)}。"
                  if None not in (row["car"], pre) else "完整窗口的分段贡献缺数。"))
    else:
        yield f"市场层面　主窗口 CAR 缺数。{STATUS.get(row['status'], row['status'])}。"
    stock = row.get("stocks")
    breadth = stock["main"]["window"] if stock else None
    key, number, detail = _key_observation(row)
    yield Table(
        ("读数", "本次结果", "研判要点"),
        [
            (f"主窗口 CAR\n{_range(main)}", _pct(main["car"]), "从首个纳入的交易日起的净超额表现"),
            (f"{marker} AR\n{report.inputs['event_date']}", _pct(row["event_ar"]), "实际收益相对模型预期的偏离"),
            ("主窗口个股上涨占比", _share(breadth["up"], breadth["count"]) if breadth else "个股广度待核实",
             "按主窗口内日线齐全的个股统计"),
            (key, number, detail),
        ], (47, 42, 83),
    )
    yield "结论与验证　经营幅度待量化。下一步核实适用规模、执行进度及业务披露。"


def _matching_facts(report: ResearchReport, key: str, evidence: dict) -> str:
    facts = report.policy_tools if key == "policy_tools" else report.policy_context.get(key, [])
    return "。".join(dict.fromkeys(fact["text"].rstrip("。") for fact in facts
                                  if any(ref["paragraph_id"] == evidence["paragraph_id"]
                                         and ref["doc_id"] == evidence["doc_id"] for ref in fact["evidence"])))


def _policy_blocks(report: ResearchReport, row: dict):
    yield "既有规则及实施增量待核实。下表列出本次行业复核所引用的政策条件。"
    evidence = {}
    for item in _hypothesis(row, report):
        for ref in item["evidence"]:
            evidence[(ref["doc_id"], ref["paragraph_id"], ref["quote"])] = ref
    if evidence:
        rows = []
        for ref in evidence.values():
            scope = [_matching_facts(report, key, ref) for key in ("target_entities", "conditions")]
            rows.append((
                f"“{ref['quote']}”\n{evidence_tags({'evidence': [ref]}, report.pages)}",
                _matching_facts(report, "policy_tools", ref) or "按所引条款。相较既有规则的变化待核实",
                "。".join(filter(None, scope)) or "适用对象和条件详见所引条款",
                "实施时间、执行进度待核实",
            ))
        yield Table(("决定判断的政策条款", "约束或支持如何变化", "适用对象与条件", "执行主体、进度和依据"),
                    rows, (54, 46, 45, 27))
    goals = report.policy_context.get("policy_objectives", [])
    if goals:
        yield "原文所述目标　" + "。".join(
            f"{item['text'].rstrip('。')}（{evidence_tags(item, report.pages)}）" for item in goals
        ) + "。"


def _uncertainties(item: dict) -> str:
    return "。".join(text.rstrip("。") for text in item["uncertainties"]) or "覆盖范围、执行力度及实际兑现待核实"


def _operating_blocks(report: ResearchReport, row: dict):
    hypotheses = _hypothesis(row, report)
    if hypotheses:
        yield Table(
            ("传导路径及原文依据", "最先受影响的业务变量", "对经营的可能影响", "触发条件及反向因素"),
            [(f"{item['hypothesis_id']} · {RELATIONSHIPS[item['relationship']]}影响\n{evidence_tags(item, report.pages)}",
              item["mechanism"], f"{DIRECTIONS[item['direction']]} · 兑现时点待核实", _uncertainties(item))
             for item in hypotheses], (34, 59, 27, 52),
        )
        yield "采用的行业复核　" + "，".join(
            f"{item['review_id']}（{'修改后确认' if item['review_status'] == 'edited' else '确认'}，{item['reviewer']}）"
            for item in hypotheses
        ) + "。"
    else:
        yield "该行业传导证据待核实。"
    yield "经营幅度　待量化。测算需核实受影响规模、原有业务基准、单位变化及实际兑现进度。"


def _historical(history: dict | None) -> str:
    if not history or history["percentile"] is None:
        return MISSING
    return f"{history['percentile']:.2%}（{history['at_or_below']}/{history['count']}）"


def _ratios(values: dict | None, amplitude: bool = False) -> str:
    if not values or values["current"] is None:
        return MISSING
    number = ".4%" if amplitude else ",.4f"
    current = format(values["current"], number)
    median = MISSING if values["median"] is None else format(values["median"], number)
    multiple = MISSING if values["ratio"] is None else f"{values['ratio']:.2f} 倍"
    return f"{current} / {median}\n{multiple} · {values['count']} 天"


def _stock_blocks(row: dict):
    stock = row.get("stocks")
    if not stock:
        yield "个股广度待核实。" + row.get("stock_status", "本次无可用个股行情快照。")
        return
    main, full = stock["main"]["window"], stock["window"]
    values = (main, full)
    total = stock["total"]
    yield Table(
        ("指标", f"主窗口 {_range(row['main_window']).splitlines()[0]}", f"完整窗口 {_range(row['full_window']).splitlines()[0]}"),
        [
            ("历史匹配、有效及缺数", *[f"{total} / {v['count']} / {total-v['count']}" for v in values]),
            ("涨、跌、平及上涨占比", *[f"{v['up']}/{v['down']}/{v['flat']} · {_share(v['up'], v['count'])}" for v in values]),
            ("中位数、等权平均与四分位差", *[
                f"{_pct(v['median'])} / {_pct(v['mean'])} / "
                + (MISSING if v["iqr"] is None else f"{100*v['iqr']:.2f} 个百分点") for v in values
            ]),
            ("跑赢市场基准、跑赢行业指数", *[
                f"{_share(v['beat_market'], v['count'])} / {_share(v['beat_industry'], v['count'])}" for v in values
            ]),
        ], (58, 57, 57),
    )
    daily = [d for d in stock["daily"] if d["count"]]
    if daily:
        yield "逐日广度　" + "，".join(
            f"{d['trade_date']} 上涨 {d['up']}/{d['count']}、下跌 {d['down']}/{d['count']}"
            for d in daily if -1 <= int(d["relative_day"]) <= 1
        ) + "。"
    if main["median"] is not None and row["main_window"]["actual"] is not None:
        yield (f"主窗口行业实际收益 {_pct(row['main_window']['actual'])}，个股收益中位数 {_pct(main['median'])}，"
               f"上涨占比 {_share(main['up'], main['count'])}。"
               "行业指数反映指数权重下的整体走势，个股中位数反映样本中间位置。")


def _reference_blocks(report: ResearchReport, row: dict):
    yield "描述性观察。公开时点仅核实到日期，按所选参考日起算主窗口。"
    comparisons = []
    for day in report.reference_dates:
        if day == report.inputs["event_date"]:
            window = row["main_window"]
            note = "本次所选参考日"
        else:
            alternate = report.reference_runs.get(day)
            window = alternate["industries"].get(row["index_code"], {}) if alternate else {}
            note = f"同口径运行 {alternate['run_id']}" if alternate else "缺同口径对照"
            main = row["main_window"]["car"]
            other = window.get("car")
            if None not in (main, other):
                tolerance = report.inputs.get("car_epsilon", CAR_EPSILON)
                note += "，接近零" if min(abs(main), abs(other)) <= tolerance else (
                    "，同向" if main * other > 0 else "，反向"
                )
        comparisons.append((day, _dates(window["dates"]) if window else MISSING, _pct(window.get("car")),
                            _pct(window.get("market_adjusted")), note))
    if comparisons:
        yield Table(("候选参考日", "主窗口实际日期", "主窗 CAR", "简单市场调整", "覆盖及方向判断"),
                    comparisons, (28, 41, 26, 31, 46), 2)


def _market_blocks(report: ResearchReport, row: dict):
    yield ("事件日与观察范围", 2)
    yield (f"采用的公开依据　{_time(report)}。{report.source_note}"
           f"主窗口 {_dates(row['main_window']['dates'])}，完整窗口 {_dates(row['full_window']['dates'])}。")
    if report.descriptive:
        yield from _reference_blocks(report, row)
    else:
        yield "按北京时间，交易日 15:00 前公开取当日为 T0，15:00 及之后或休市日公开取随后首个交易日。"
        raw = report.inputs.get("event_reference_at") or ""
        intraday = "T" in raw and time(9, 30) <= datetime.fromisoformat(raw).time() < time(15)
        if intraday or any(term in report.publication_label for term in ("盘中", "午间", "15:00 前")):
            yield "日频 T0 收益覆盖整日交易。公开在盘中时，该收益含公告前的交易时段。"
    yield ("收益的方向、时点和延续", 2)
    marker = _marker(report)
    phases = [(name.replace("事件日", marker), value) for name, value in row["phases"]]
    phases.extend((("主窗口", row["main_window"]), ("完整窗口", row["full_window"])))
    yield Table(
        ("阶段", "相对日与日期", "行业实际收益", "基准实际收益", "市场模型 AR/CAR", "简单市场调整"),
        [(label, _range(window), *(_pct(window[key]) if window["dates"] else "—"
                                   for key in ("actual", "benchmark", "car", "market_adjusted"))) for label, window in phases],
        (25, 43, 24, 24, 28, 28), 2,
    )
    yield _phase_result(row, marker)
    modeled, simple = row["main_window"]["car"], row["main_window"]["market_adjusted"]
    if None not in (modeled, simple) and modeled * simple < 0:
        yield f"主窗口市场模型 CAR 为 {_pct(modeled)}，简单市场调整为 {_pct(simple)}，方向对收益调整口径敏感。"
    metrics = row.get("index_metrics", {})
    yield (f"同长度历史分位　主窗口 {_dates(row['main_window']['dates'])} 为 {_historical(row.get('main_history'))}，"
           f"完整窗口 {_dates(row['full_window']['dates'])} 为 {_historical(metrics.get('historical'))}。分位描述历史排序。")
    yield ("量价与交易强度", 2)
    ratios = metrics.get("ratios", {})
    sector, market = (ratios.get(code, {}) for code in (row["index_code"], report.inputs["benchmark_code"]))
    yield Table(
        ("指标", "行业指数", "市场基准", "读法"),
        [("事件日成交额倍率", _ratios(sector.get("amount")), _ratios(market.get("amount")), "相对自身常态的交易活跃程度"),
         ("事件日振幅倍率", _ratios(sector.get("amplitude"), True), _ratios(market.get("amplitude"), True), "相对自身常态的盘中波幅")],
        (37, 45, 45, 45),
    )
    start, end = REFERENCE_OFFSETS
    yield f"每组读数为当天值 / 自身历史中位数、倍率及有效天数。参考窗口 [{start},{end}]，成交额使用各自数据源单位。"
    for field, name in (("amount", "成交额"), ("amplitude", "振幅")):
        industry_multiple, benchmark_multiple = (item.get(field, {}).get("ratio") for item in (sector, market))
        if None not in (industry_multiple, benchmark_multiple):
            yield (f"T0 行业{name}为自身常态的 {industry_multiple:.2f} 倍，基准为 {benchmark_multiple:.2f} 倍。"
                   f"行业当日实际收益 {_pct(row['event_return'])}。")
            break
    yield ("个股覆盖与分化", 2)
    yield from _stock_blocks(row)


def _validation_blocks(report: ResearchReport, row: dict):
    hypotheses = _hypothesis(row, report)
    main = row["main_window"]
    matchup = row.get("direction_comparison", "待核实")
    matched = f"主窗口 {_pct(main['car'])}。完整窗方向核对 {matchup}。"
    yield Table(
        ("待判断的问题", "当前证据与范围", "影响判断的下一条证据"),
        [
            ("经营渠道是否成立", f"复核假设方向 {_direction(hypotheses)}。政策条款和传导依据见前文，实施范围待核实。",
             "细则、资格名录、资金下达或执行记录"),
            ("市场与复核假设的方向", matched,
             "公司业务敞口、已确认的执行条件及可比对照"),
            ("事前波动与同期因素", f"{_marker(report)}前 CAR {_pct(row['phases'][0][1]['car'])}。同期宏观、行业及公司事项待核查。",
             "同期公告与市场资料、有效对照或统计检验"),
            ("行业经营是否兑现", "经营幅度待量化。补充实施进度和经营数据后可验证。",
             "行业统计、项目资料或公司经营披露"),
        ], (35, 74, 63),
    )
    conclusion = (f"截至 {report.event_window[1]}，主窗口行业实际收益 {_pct(main['actual'])}，"
                  f"主窗 CAR {_pct(main['car'])}。{_phase_result(row, _marker(report))}")
    if stock := row.get("stocks"):
        breadth = stock["main"]["window"]
        conclusion += f" 主窗个股上涨占比 {_share(breadth['up'], breadth['count'])}。"
    yield (f"{conclusion} 复核传导方向为{_direction(hypotheses)}，经营幅度待量化。"
           "估计政策独立贡献需要核对同期事件并建立可信对照。")


def _rankings(stock: dict):
    ranked = [item for item in stock["main"]["stocks"] if item["window_return"] is not None]
    if not ranked:
        return
    leaders = ranked[:3]
    laggards = list(reversed(ranked[max(len(leaders), len(ranked)-3):]))
    full = {item["code"]: item["window_return"] for item in stock["stocks"]}
    yield ("主窗口收益排序", 2)
    yield Table(("主窗排序", "证券代码", "证券简称", "主窗实际收益", "完整窗实际收益"),
                [(side, item["code"], item["name"], _pct(item["window_return"]), _pct(full[item["code"]]))
                 for side, group in (("主窗前列", leaders), ("主窗后列", laggards)) for item in group],
                (30, 27, 43, 36, 36), 3)


def _appendix(report: ResearchReport, row: dict):
    left, right = report.inputs.get("estimation_window", ESTIMATION_WINDOW)
    yield Table(
        ("项目", "计算说明及本次口径"),
        [
            ("实际收益及个股", "日收益为当日收盘除以前一交易日收盘减 1，区间收益按日复利。"
             "个股用后复权收盘价和事件日历史行业样本。窗口要求日线齐全，跑赢按同窗收益严格比较。"),
            ("市场模型 AR/CAR", f"估计窗 [{left},{right}]，至少 {report.inputs.get('minimum_observations', MIN_OBSERVATIONS)} 对有效观测。"
             "OLS 预期收益为 α + β × 基准收益，AR 为实际收益减预期收益，CAR 为日 AR 累加。"),
            ("简单市场调整与方向", f"逐日行业收益减同期基准收益后加总。完整窗方向分类带为 ±"
             f"{100 * report.inputs.get('car_epsilon', CAR_EPSILON):.2f} 个百分点。"),
            ("历史分位和量价", "在估计期滑动同长度完整窗口，按不高于本次的 CAR 占比计算。"
             "成交额和振幅以各自历史中位数为基准，振幅为当日高低点差除以前一日收盘。"),
        ], (42, 130),
    )
    coverage = report.market_coverage
    if coverage:
        codes = (row["index_code"], report.inputs["benchmark_code"])
        yield "指数行情覆盖　" + "，".join(
            f"{code} {coverage[code]['observed']}/{coverage[code]['expected']} 日，"
            f"缺 {coverage[code]['expected'] - coverage[code]['observed']} 日，重复 {coverage[code]['duplicates']} 条"
            for code in codes if code in coverage
        ) + "。"
    yield ("回归参数", 2)
    yield Table(("样本状态", "有效/计划", "估计期", "α", "β", "R²"),
                [(STATUS.get(row["status"], row["status"]), f"{row['n_obs']}/{row.get('nominal_observations', 100)}",
                  f"{row['estimation_start']} 至 {row['estimation_end']}",
                  *(format_coefficient(row[key]) for key in ("alpha", "beta", "r_squared")))],
                (28, 25, 47, 24, 24, 24), 3)
    daily = [day for day in report.daily_rows if day["index_code"] == row["index_code"]]
    stock = row.get("stocks")
    yield Charts(row["index_code"], row["index_name"], daily, stock["daily"] if stock else None, stock["total"] if stock else 0)
    yield ("逐日结果", 2)
    yield Table(
        ("相对日", "交易日", "行业收盘", "基准收盘", "实际收益", "基准收益", "预期收益", "AR", "CAR"),
        [(day["relative_day"], day["trade_date"], *(
            f"{float(day[key]):,.2f}" if day.get(key) not in ("", None) else MISSING for key in ("industry_close", "benchmark_close")
        ), *(_pct(day[key]) for key in ("actual_return", "benchmark_return", "expected_return", "abnormal_return", "car")))
         for day in daily],
        (14, 25, 20, 20, 19, 19, 19, 18, 18), 2,
    )
    if stock:
        yield ("逐日个股覆盖", 2)
        yield Table(("交易日", "有效", "上涨", "下跌", "持平", "缺数"),
                    [(d["trade_date"], *(str(d[key]) for key in ("count", "up", "down", "flat")), str(stock["total"]-d["count"]))
                     for d in stock["daily"]], (42, 26, 26, 26, 26, 26), 1)
        yield from _rankings(stock)


def _evidence_blocks(report: ResearchReport, row: dict):
    metadata = report_metadata(report)
    if not any(label == "政策材料版本" for label, _ in metadata):
        metadata.insert(1, ("政策材料版本", report.material_id))
    metadata.insert(2, ("原文依据", "、".join(dict.fromkeys(evidence_tags(h, report.pages) for h in _hypothesis(row, report))) or "待核实"))
    if stock := row.get("stocks"):
        metadata.append(("个股快照", f"{stock['snapshot_id']}。分类表更新 {stock['classification_updated_through']}，"
                         f"接口失败 {len(stock['quote_errors'])} 只。"))
    for day, ref in report.reference_runs.items():
        metadata.append(("参考日对照", f"{day} · {ref['run_id']} · {ref['snapshot_id']}"))
    metadata.append(("经营与同期证据", "独立经营披露和同期事项待核实"))
    yield Metadata(metadata)


def report_sections(report: ResearchReport):
    row = report.outcomes[0]
    yield "核心判断", summary_blocks(report, row)
    yield "一、政策改变了哪项经营条件", _policy_blocks(report, row)
    yield "二、政策如何传导到行业", _operating_blocks(report, row)
    yield "三、市场在什么时候、以什么方式反应", _market_blocks(report, row)
    yield "四、证据如何支持结论，哪些变化会改变判断", _validation_blocks(report, row)
    yield "附录一　数据口径与图表", _appendix(report, row)
    yield "附录二　证据和版本", _evidence_blocks(report, row)
