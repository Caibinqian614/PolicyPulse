"""The same report sections and displayed values for the web and Word."""

from dataclasses import dataclass
from datetime import datetime, time

from config.settings import ESTIMATION_WINDOW, MARKET_BENCHMARK
from src.market.index_diagnostics import REFERENCE_OFFSETS
from src.report.research_report import (
    DIRECTIONS, LIMITATION, RELATIONSHIPS, STATUS, ResearchReport, evidence_tags, format_coefficient,
    format_percent, report_metadata,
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


@dataclass(frozen=True)
class Metadata:
    rows: list[tuple[str, str]]


OPERATING_STATUS = "经营幅度待量化。现有归档提供政策条款与行业传导假设，估算需核实适用规模、公告前基准及实际执行或业务披露。"


def _label(row: dict) -> str:
    return f"{row['index_name']}（{row['index_code']}）"


def _pct(value) -> str:
    return format_percent(value)


def _share(count: int | None, total: int) -> str:
    return "—" if count is None or not total else f"{count / total:.2%}（{count}/{total}）"


def _range(window: dict) -> str:
    if not window["dates"]:
        return "未覆盖"
    left, right = window["offsets"]
    first, last = window["dates"]
    return f"[{left:+d},{right:+d}]\n{first}" + (f" 至 {last}" if first != last else "")


def summary_blocks(report: ResearchReport) -> list:
    blocks = []
    if report.hypotheses:
        primary = report.hypotheses[0]
        blocks.append(f"政策与行业　{primary['industry_name']}的复核路径为"
                      f"{RELATIONSHIPS[primary['relationship']]}、{DIRECTIONS[primary['direction']]}。"
                      f"{primary['mechanism']}（{evidence_tags(primary, report.pages)}）")
        if len(report.hypotheses) > 1:
            blocks.append("其余已复核行业及传导依据见下表和「政策变化与传导路径」。")
    blocks.append(OPERATING_STATUS)
    rows = []
    for row in report.outcomes:
        main = row["main_window"]
        stock = row.get("stocks")
        breadth = stock["main"]["window"] if stock else None
        channels = dict.fromkeys(f"{RELATIONSHIPS[h['relationship']]}·{DIRECTIONS[h['direction']]}"
                                 for h in report.hypotheses if h["industry_code"] == row["index_code"])
        rows.append((_label(row), "、".join(channels) or "待核实", _pct(row["event_ar"]), _pct(main["actual"]), _pct(main["car"]),
                     _pct(row["car"]), _share(breadth["up"], breadth["count"]) if breadth else "—"))
    blocks.append(Table(
        ("行业", "传导判断", "事件日 AR", "主窗实际", "主窗 CAR", "完整窗 CAR", "主窗个股上涨"),
        rows, (24, 23, 23, 24, 23, 23, 32), 2,
    ))
    left, right = report.inputs["event_window"]
    marker = "参考日" if report.descriptive else "事件日"
    blocks.append(f"主窗口从{marker}起至 T{right:+d}。完整窗口为 [{left:+d},{right:+d}]。"
                  "完整窗包含事件日前的交易，收益幅度以各自窗口为准。")
    for row in report.outcomes:
        main = row["main_window"]
        pre = row["phases"][0][1]
        if main["car"] is None:
            blocks.append(f"{_label(row)}　主窗 CAR 待计算。{STATUS.get(row['status'], row['status'])}。")
            continue
        later = row["phases"][2][1]["car"]
        direction = ""
        if later is not None and row["event_ar"] not in ("", None):
            product = float(row["event_ar"]) * later
            direction = "随后首个交易日 AR 转向。" if product < 0 else "随后首个交易日 AR 同向。" if product > 0 else ""
        blocks.append(f"{_label(row)}　{marker}实际收益 {_pct(row['event_return'])}。"
                      f"主窗相对模型偏离 {_pct(main['car'])}。{direction}"
                      f"事件日前 CAR {_pct(pre['car'])}。")
        if metrics := row.get("index_metrics"):
            ratios = metrics["ratios"][row["index_code"]]
            details = [f"{name}为历史中位数的 {ratios[key]['ratio']:.2f} 倍"
                       for key, name in (("amount", "成交额"), ("amplitude", "振幅"))
                       if ratios[key]["ratio"] is not None]
            if details:
                blocks.append(f"{_label(row)}　{marker}" + "，".join(details) + "。")
    return blocks


def _policy_blocks(report: ResearchReport):
    yield "既有规则及实际变化待核实。下列政策工具、对象和适用条件可按段号回查。"
    for title, facts in (
        ("政策工具", report.policy_tools), ("政策目标", report.policy_context.get("policy_objectives", [])),
        ("适用对象", report.policy_context.get("target_entities", [])),
        ("实施条件", report.policy_context.get("conditions", [])),
    ):
        if facts:
            yield (title + "\n" + "\n".join(
                f"{fact['text']}（{evidence_tags(fact, report.pages)}）" for fact in facts
            ))
    for h in report.hypotheses:
        action = "修改后确认" if h["review_status"] == "edited" else "确认"
        yield (f"{h['industry_name']}（{h['industry_code']}）　{h['hypothesis_id']} · "
               f"{RELATIONSHIPS[h['relationship']]}影响 · {DIRECTIONS[h['direction']]} · "
               f"{action}（复核 {h['review_id']}，{h['reviewer']}）")
        yield h["mechanism"]
        for ref in h["evidence"]:
            yield f"{evidence_tags({'evidence': [ref]}, report.pages)}　“{ref['quote']}”"
        for item in h["uncertainties"]:
            yield f"待核实　{item}"


def _operating_blocks(report: ResearchReport):
    yield OPERATING_STATUS
    yield Table(
        ("行业", "已复核传导与定位", "量化所需证据"),
        [(f"{h['industry_name']} {h['industry_code']}", f"{h['mechanism']}（{evidence_tags(h, report.pages)}）",
          "、".join(item.rstrip("。") for item in h["uncertainties"]) or "适用业务规模、执行基准及实际兑现进度")
         for h in report.hypotheses],
        (28, 86, 58),
    )
    yield "测算需注明受影响规模及分母、公告前基准、责任主体和兑现期。经营数据可核对后，再估算收入、成本、现金流或其他相关指标。"


def _historical(history: dict | None) -> str:
    if not history or history["percentile"] is None:
        return "—"
    return f"{history['percentile']:.2%}（{history['at_or_below']}/{history['count']}）"


def _multiple(value: dict, field: str) -> str:
    return "—" if value[field] is None else f"{value[field]:,.4f}"


def _ratio_rows(metrics: dict, row: dict, report: ResearchReport):
    for name, code in ((row["index_name"], row["index_code"]), (MARKET_BENCHMARK[0], report.inputs["benchmark_code"])):
        ratio = metrics["ratios"][code]
        for label, values in (("成交额", ratio["amount"]), ("振幅", ratio["amplitude"])):
            formatted = _multiple if label == "成交额" else lambda series, key: (
                "—" if series[key] is None else f"{series[key]:.4%}"
            )
            multiple = values["ratio"]
            yield (name, label, formatted(values, "current"), formatted(values, "median"),
                   "—" if multiple is None else f"{multiple:.2f} 倍", str(values["count"]))


def _stock_blocks(row: dict, report: ResearchReport):
    stock = row.get("stocks")
    if not stock:
        yield row.get("stock_status", (
            "该运行尚无个股行情快照。" if report.inputs["industry_selection"] == "reviewed_imported_policy"
            else "示例快照覆盖行业指数与市场基准。个股指标待对应的历史成分和日线资料。"
        ))
        return
    main, full = stock["main"]["window"], stock["window"]
    breadth_rows = []
    for label, value in (("主窗口", main), ("完整窗口", full)):
        breadth_rows.append((label, f"{value['count']}/{stock['total']}",
                             f"{value['up']}/{value['down']}/{value['flat']}",
                             _share(value["up"], value["count"]), _pct(value["median"]), _pct(value["mean"])))
    yield Table(("窗口", "有效/匹配", "涨/跌/平", "上涨占比", "中位数", "等权平均"),
                breadth_rows, (22, 24, 24, 38, 32, 32), 1)
    yield Table(
        ("窗口", "四分位差（百分点）", "跑赢市场基准", "跑赢行业指数"),
        [(label, "—" if value["iqr"] is None else f"{value['iqr'] * 100:.2f}",
          _share(value["beat_market"], value["count"]), _share(value["beat_industry"], value["count"]))
         for label, value in (("主窗口", main), ("完整窗口", full))],
        (28, 44, 50, 50), 1,
    )
    yield f"历史行业归属匹配 {stock['total']} 只。各指标以该窗口日线齐全的样本为分母。"
    yield Table(
        ("日期", "上涨", "下跌", "持平", "缺数"),
        [(day["trade_date"], str(day["up"]), str(day["down"]), str(day["flat"]), str(stock["total"]-day["count"]))
         for day in stock["daily"]], (44, 32, 32, 32, 32), 1,
    )
    ranked = [item for item in stock["main"]["stocks"] if item["window_return"] is not None]
    leaders = ranked[:3]
    laggards = list(reversed(ranked[max(len(leaders), len(ranked) - 3):]))
    if leaders:
        yield Table(("主窗口排序", "证券代码", "证券简称", "实际收益"),
                    [(side, item["code"], item["name"], _pct(item["window_return"]))
                     for side, batch in (("前列", leaders), ("后列", laggards)) for item in batch],
                    (40, 36, 56, 40), 3)
        yield "个股收益排名用于观察分化。企业政策敞口与指数权重贡献可结合业务披露和时点权重另行核实。"


def _market_blocks(report: ResearchReport):
    date = report.inputs.get("event_reference_at") or report.inputs.get("published_date", "待核实")
    yield f"公开时间　{date}" + (f"（{report.publication_label}）" if report.publication_label else "")
    if report.source_note:
        yield report.source_note
    if report.descriptive:
        yield "描述性观察。公开时点仅核实到日期。主窗口从所选参考日起算。"
    elif ("盘中" in report.publication_label or "午间" in report.publication_label
          or not report.publication_label and date != "待核实"
          and "T" in date and time(9, 30) <= datetime.fromisoformat(date).time() < time(15)):
        yield "公告日收盘到收盘的日收益覆盖整天，其中包含公告前的交易时段。"
    coverage = report.inputs.get("coverage", {})
    if coverage:
        yield "指数行情覆盖　" + "，".join(
            f"{key} {value['observed']}/{value['expected']} 个交易日" for key, value in coverage.items()
        ) + "。"
    for row in report.outcomes:
        yield (_label(row), 2)
        phases = [*row["phases"], ("主窗口", row["main_window"]), ("完整窗口", row["full_window"])]
        yield Table(
            ("阶段", "相对日与日期", "行业实际", "基准实际", "AR 或 CAR"),
            [(label, _range(window), _pct(window["actual"]), _pct(window["benchmark"]), _pct(window["car"]))
             for label, window in phases], (28, 60, 28, 28, 28), 2,
        )
        metrics = row.get("index_metrics")
        yield f"同长度历史分位　主窗 {_historical(row.get('main_history'))}，完整窗 {_historical(metrics['historical'] if metrics else None)}。"
        if metrics:
            yield ("成交与振幅", 3)
            yield Table(("指数", "指标", "事件日", "历史中位数", "倍率", "有效天数"),
                        list(_ratio_rows(metrics, row, report)), (26, 24, 31, 33, 32, 26), 2)
            start, end = REFERENCE_OFFSETS
            yield f"参考窗口为 [{start},{end}] 个交易日。成交额按来源单位比较，振幅为当日高低点差除以前一交易日收盘。"
        else:
            yield "历史分位及量价指标待指数日线快照。"
        daily = [day for day in report.daily_rows if day["index_code"] == row["index_code"]]
        stock = row.get("stocks")
        yield Charts(row["index_code"], row["index_name"], daily, stock["daily"] if stock else None)
        yield ("个股广度与分化", 3)
        yield from _stock_blocks(row, report)


def _validation_blocks(report: ResearchReport):
    yield LIMITATION
    for row in report.outcomes:
        main = row["main_window"]
        simple = main["market_adjusted"]
        modeled = main["car"]
        sensitivity = ("两种口径的方向不同。" if None not in (modeled, simple) and modeled * simple < 0 else "")
        yield (f"{_label(row)}　主窗市场模型 CAR {_pct(modeled)}，简单市场调整 {_pct(simple)}，"
               f"完整窗市场模型 CAR {_pct(row['car'])}。{sensitivity}"
               + (f"完整窗方向核对 {row['direction_comparison']}。" if "direction_comparison" in row else ""))
    if report.descriptive:
        rows = []
        for date in report.reference_dates:
            ref = report.reference_runs.get(date)
            for row in report.outcomes:
                if date == report.inputs["event_date"]:
                    rows.append((date, _label(row), _pct(row["main_window"]["car"]), report.run_id))
                else:
                    value = ref["industries"][row["index_code"]]["car"] if ref else None
                    rows.append((date, _label(row), _pct(value), ref["run_id"] if ref else "缺同口径归档"))
        if rows:
            yield Table(("候选参考日", "行业", "主窗 CAR", "依据"), rows, (34, 40, 34, 64))
    yield "同期政策、行业及公司事项待结合各交易日的独立来源核查。经营判断可在实施细则、行业统计或公司披露更新后复核。"


def _appendix(report: ResearchReport):
    start, end = report.inputs.get("estimation_window", ESTIMATION_WINDOW)
    yield f"估计窗口 [{start},{end}]。实际收益按日复利，AR 为实际日收益减市场模型预期，CAR 为区间内日 AR 加总。"
    yield "简单市场调整为行业日收益减同期基准日收益后加总。历史分位是估计期同长度窗口的描述性排序。"
    yield "个股采用事件日历史行业归属和后复权收盘价，四分位差为第 75 与第 25 分位数之差。"
    yield ("回归参数", 2)
    yield Table(
        ("行业", "有效估计观测", "估计期", "α", "β", "R²"),
        [(_label(row), str(row["n_obs"]), f"{row['estimation_start']} 至 {row['estimation_end']}",
          *(format_coefficient(row[key]) for key in ("alpha", "beta", "r_squared")))
         for row in report.outcomes],
        (27, 27, 47, 23, 24, 24), 3,
    )
    yield ("逐日结果", 2)
    yield Table(("行业", "交易日", "实际收益", "基准收益", "预期收益", "AR", "CAR"),
                [(row["index_name"], row["trade_date"], *(_pct(row[key]) for key in (
                    "actual_return", "benchmark_return", "expected_return", "abnormal_return", "car")))
                 for row in report.daily_rows], (25, 29, 24, 24, 24, 23, 23), 2)
    metadata = report_metadata(report)
    for row in report.outcomes:
        if stock := row.get("stocks"):
            metadata.append(("个股快照", f"{_label(row)} {stock['snapshot_id']}。"
                             f"分类表更新 {stock['classification_updated_through']}，接口失败 {len(stock['quote_errors'])} 只。"))
    for date, ref in report.reference_runs.items():
        metadata.append(("参考日对照", f"{date} · {ref['run_id']} · {ref['snapshot_id']}"))
    yield Metadata(metadata)


def report_sections(report: ResearchReport):
    yield "核心结论", summary_blocks(report)
    yield "政策变化与传导路径", _policy_blocks(report)
    yield "行业经营影响与幅度", _operating_blocks(report)
    yield "市场反应", _market_blocks(report)
    yield "证据核查与更新条件", _validation_blocks(report)
    yield "附录 计算口径与来源", _appendix(report)
