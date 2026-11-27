"""Cross-sectional returns for a fixed event-day industry cohort."""

from statistics import mean, median, quantiles


def _optional_return(value: str | float | None) -> float | None:
    return float(value) if value not in (None, "") else None


def _breadth(returns: list[float], market: float | None, industry: float | None) -> dict:
    valid = len(returns)
    lower, _, upper = quantiles(returns, n=4, method="inclusive") if valid >= 2 else (None, None, None)
    return {
        "count": valid,
        "up": sum(value > 0 for value in returns),
        "down": sum(value < 0 for value in returns),
        "flat": sum(value == 0 for value in returns),
        "mean": mean(returns) if valid else None,
        "median": median(returns) if valid else None,
        "iqr": upper - lower if lower is not None else None,
        "beat_market": sum(value > market for value in returns) if valid and market is not None else None,
        "beat_industry": sum(value > industry for value in returns) if valid and industry is not None else None,
        "market_return": market,
        "industry_return": industry,
    }


def calculate_stock_diagnostics(quotes: dict, sessions: tuple[str, ...], daily: list[dict]) -> dict:
    by_day = {session: [] for session in sessions[1:]}
    stocks = []
    for code, quote in quotes.items():
        values = quote["closes"]
        prices = [values.get(day) for day in sessions]
        daily_returns = [
            current / previous - 1 if previous is not None and current is not None else None
            for previous, current in zip(prices, prices[1:])
        ]
        for session, value in zip(sessions[1:], daily_returns):
            if value is not None:
                by_day[session].append(value)
        stocks.append({
            "code": code,
            "name": quote["name"],
            "window_return": prices[-1] / prices[0] - 1 if None not in prices else None,
            "daily": daily_returns,
        })

    aggregate = [
        {
            "trade_date": day["trade_date"],
            "relative_day": day["relative_day"],
            **_breadth(
                by_day[day["trade_date"]], _optional_return(day["benchmark_return"]),
                _optional_return(day["actual_return"]),
            ),
        }
        for day in daily
    ]
    final = daily[-1]
    window = _breadth(
        [stock["window_return"] for stock in stocks if stock["window_return"] is not None],
        _optional_return(final["cumulative_benchmark_return"]), _optional_return(final["cumulative_actual_return"]),
    )
    stocks.sort(key=lambda item: (
        item["window_return"] is None, -(item["window_return"] or 0), item["code"],
    ))
    return {"total": len(quotes), "window": window, "daily": aggregate, "stocks": stocks}
