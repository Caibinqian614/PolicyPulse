"""Render the two return charts used in the report appendix."""

from io import BytesIO

from matplotlib.figure import Figure
from matplotlib.font_manager import FontProperties, fontManager
from matplotlib.ticker import PercentFormatter

from src.report.presentation import Charts


def chart_image(chart: Charts) -> BytesIO:
    figure = Figure(figsize=(6.5, 2.02), dpi=230, layout="constrained")
    actual, abnormal = figure.subplots(1, 2)
    dates = chart.dates
    event = dates.index(next(row["trade_date"] for row in chart.daily if int(row["relative_day"]) == 0))
    ticks = sorted({*range(0, len(dates), 2 if len(dates) > 7 else 1), event, len(dates) - 1})
    teal, slate, rust = "#215B72", "#586C86", "#A6513E"
    installed = {entry.name for entry in fontManager.ttflist}
    chinese = next((name for name in ("SimSun", "Noto Serif CJK SC", "Songti SC", "Microsoft YaHei")
                    if name in installed), None)
    latin = next(name for name in ("Times New Roman", "Liberation Serif", "DejaVu Serif") if name in installed)
    families = [latin, chinese] if chinese else [latin]
    title_font = FontProperties(family=families, size=9)
    legend_font = FontProperties(family=families, size=7.5)
    axis_font = FontProperties(family=latin, size=7.5)

    for panel in (actual, abnormal):
        panel.spines[:].set_visible(False)
        panel.set_axisbelow(True)
        panel.grid(axis="y", color="#DFE6EC", linewidth=.65)
        panel.axvline(event, color=slate, linewidth=.8, linestyle=":")
        panel.axhline(0, color="#9AA9B6", linewidth=.65, zorder=1)
        panel.set_xticks(ticks, [dates[i][5:] for i in ticks], rotation=25 if len(ticks) > 6 else 0)
        panel.tick_params(axis="both", length=0, colors="#374A5B")
        panel.yaxis.set_major_formatter(PercentFormatter(1, decimals=1))
        for tick in (*panel.get_xticklabels(), *panel.get_yticklabels()):
            tick.set_fontproperties(axis_font)

    actual.set_title("累计实际收益" if chinese else "Cumulative actual returns", fontproperties=title_font, loc="left")
    actual.plot(chart.values("cumulative_actual_return"), color=teal, marker="o", markersize=3,
                label="行业" if chinese else "Industry")
    actual.plot(chart.values("cumulative_benchmark_return"), color=slate, marker="s", markersize=3,
                label="沪深 300" if chinese else "CSI 300")
    actual.legend(prop=legend_font, frameon=False, loc="best", ncol=2)
    abnormal.set_title("累计异常收益（CAR）" if chinese else "Cumulative abnormal return", fontproperties=title_font, loc="left")
    abnormal.plot(chart.values("car"), color=rust, marker="o", markersize=3)

    buffer = BytesIO()
    figure.savefig(buffer, format="png", facecolor="white")
    buffer.seek(0)
    return buffer
