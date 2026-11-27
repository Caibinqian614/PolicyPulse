"""Compact Word figures from the archived daily report rows."""

from io import BytesIO

from matplotlib.figure import Figure
from matplotlib.font_manager import FontProperties, fontManager
from matplotlib.ticker import PercentFormatter

from src.report.presentation import Charts


def _values(chart: Charts, key: str) -> list[float | None]:
    return [float(row[key]) if row.get(key) not in ("", None) else None for row in chart.daily]


def chart_image(chart: Charts) -> BytesIO:
    figure = Figure(figsize=(6.8, 3.3 if chart.breadth else 2.05), dpi=180, layout="constrained")
    if chart.breadth:
        grid = figure.add_gridspec(2, 2)
        panels = [figure.add_subplot(grid[0, :]), figure.add_subplot(grid[1, 0]), figure.add_subplot(grid[1, 1])]
    else:
        panels = figure.subplots(1, 2, squeeze=False)[0]
    dates = [row["trade_date"][5:] for row in chart.daily]
    xs = list(range(len(dates)))
    event = next(i for i, row in enumerate(chart.daily) if int(row["relative_day"]) == 0)
    width = 2 if len(dates) > 7 else 1
    ticks = sorted({*range(0, len(dates), width), event, len(dates) - 1})
    teal, slate, orange = "#176A73", "#64748B", "#B95336"
    installed = {entry.name for entry in fontManager.ttflist}
    family = next((name for name in ("Microsoft YaHei", "Noto Sans CJK SC", "PingFang SC", "SimHei")
                   if name in installed), None)
    title_font = FontProperties(family=family, size=8)
    legend_font = FontProperties(family=family, size=6)

    def label(chinese: str, fallback: str) -> str:
        return chinese if family else fallback

    for panel in panels:
        panel.spines[["top", "right"]].set_visible(False)
        panel.grid(axis="y", alpha=.17)
        panel.axvline(event, color=slate, linewidth=.7, linestyle=":")
        panel.set_xticks(ticks, [dates[i] for i in ticks], fontsize=6, rotation=30 if len(dates) > 5 else 0)
        panel.tick_params(axis="y", labelsize=6)
    actual, abnormal = panels[:2]
    actual.set_title(label("图 1  累计实际收益与累计异常收益", "1  Cumulative actual returns and CAR"), fontproperties=title_font)
    actual.plot(xs, _values(chart, "cumulative_actual_return"), color=teal, marker="o", markersize=2,
                label=label("行业", "Industry"))
    actual.plot(xs, _values(chart, "cumulative_benchmark_return"), color=slate, marker="o", markersize=2,
                label=label("基准", "Market"))
    actual.plot(xs, _values(chart, "car"), color=orange, linestyle="--", marker="o", markersize=2, label="CAR")
    actual.legend(prop=legend_font, frameon=False, loc="best", ncol=3 if chart.breadth else 1)
    abnormal.set_title(label("图 2  每日 AR 及事件分段", "2  Daily AR and event phases"), fontproperties=title_font)
    values = _values(chart, "abnormal_return")
    valid = [(index, value) for index, value in enumerate(values) if value is not None]
    abnormal.bar([i for i, _ in valid], [value for _, value in valid],
                 color=[orange if value < 0 else teal for _, value in valid])
    for panel in (actual, abnormal):
        panel.yaxis.set_major_formatter(PercentFormatter(1, decimals=1))
    if chart.breadth:
        shares = panels[2]
        shares.set_title(label("图 3  逐日个股涨跌分布", "3  Daily stock breadth"), fontproperties=title_font)
        bottom = [0] * len(xs)
        for key, text, color in (("up", label("上涨", "Up"), orange), ("down", label("下跌", "Down"), teal),
                                 ("flat", label("持平", "Flat"), slate), ("missing", label("缺数", "Missing"), "#BAC1CA")):
            values = [chart.members - row["count"] if key == "missing" else row[key] for row in chart.breadth]
            shares.bar(xs, values, bottom=bottom, color=color, label=text)
            bottom = [previous + value for previous, value in zip(bottom, values)]
        shares.legend(prop=legend_font, frameon=False, ncol=4, loc="lower center", bbox_to_anchor=(.5, -.42))
    buffer = BytesIO()
    figure.savefig(buffer, format="png")
    buffer.seek(0)
    return buffer
