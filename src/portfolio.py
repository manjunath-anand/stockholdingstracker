from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PortfolioValue:
    market_value: float
    previous_close_value: float
    pnl: float


def calculate_portfolio_value(
    holdings: dict[str, int],
    prices: dict[str, float],
    previous_closes: dict[str, float],
) -> PortfolioValue:
    active_symbols = {symbol for symbol, quantity in holdings.items() if quantity > 0}
    missing_prices = sorted(active_symbols - prices.keys())
    missing_closes = sorted(active_symbols - previous_closes.keys())
    if missing_prices or missing_closes:
        missing = sorted(set(missing_prices) | set(missing_closes))
        raise ValueError(f"Waiting for complete price and previous-close data: {', '.join(missing)}")

    market_value = sum(holdings[symbol] * prices[symbol] for symbol in active_symbols)
    previous_close_value = sum(
        holdings[symbol] * previous_closes[symbol] for symbol in active_symbols
    )
    return PortfolioValue(
        market_value=market_value,
        previous_close_value=previous_close_value,
        pnl=market_value - previous_close_value,
    )
