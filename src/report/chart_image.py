"""Compact Word figures from the archived daily report rows."""

from io import BytesIO

from matplotlib.figure import Figure
from matplotlib.font_manager import FontProperties, fontManager
from matplotlib.ticker import PercentFormatter

from src.report.presentation import Charts


def _values(chart: Charts, key: str) -> list[float | None]:
    return [float(row[key]) if row.get(key) not in ("", None) else None for row in chart.daily]


def chart_image(chart: Charts) -> BytesIO:
    count = 3 if chart.breadth else 2
    figure = Figure(figsize=(6.8, 1.85), dpi=180, layout="constrained")
    panels = figure.subplots(1, count, squeeze=False)[0]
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
    actual.set_title(label("累计实际收益", "Cumulative price return"), fontproperties=title_font)
    actual.plot(xs, _values(chart, "cumulative_actual_return"), color=teal, marker="o", markersize=2,
                label=label("行业", "Industry"))
    actual.plot(xs, _values(chart, "cumulative_benchmark_return"), color=slate, marker="o", markersize=2,
                label=label("基准", "Market"))
    abnormal.set_title(label("异常收益", "Abnormal return"), fontproperties=title_font)
    values = _values(chart, "abnormal_return")
    valid = [(index, value) for index, value in enumerate(values) if value is not None]
    abnormal.bar([i for i, _ in valid], [value for _, value in valid], color=orange, alpha=.75,
                 label=label("日 AR", "Daily AR"))
    abnormal.plot(xs, _values(chart, "car"), marker="o", markersize=2, color=teal, label="CAR")
    for panel in (actual, abnormal):
        panel.yaxis.set_major_formatter(PercentFormatter(1, decimals=1))
        panel.legend(prop=legend_font, frameon=False, loc="best")
    if chart.breadth:
        shares = panels[2]
        shares.set_title(label("逐日涨跌家数", "Daily stock breadth"), fontproperties=title_font)
        for key, text, color in (("up", label("上涨", "Up"), orange), ("down", label("下跌", "Down"), teal),
                                 ("flat", label("持平", "Flat"), slate)):
            shares.plot(xs, [row[key] for row in chart.breadth], marker="o", markersize=2, color=color, label=text)
        shares.legend(prop=legend_font, frameon=False, loc="best")
    buffer = BytesIO()
    figure.savefig(buffer, format="png")
    buffer.seek(0)
    return buffer
