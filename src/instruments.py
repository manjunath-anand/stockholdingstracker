from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any


@dataclass(frozen=True)
class Instrument:
    symbol: str
    token: str
    exchange_segment: str = "nse_cm"

    def subscription_token(self) -> dict[str, str]:
        return {
            "instrument_token": self.token,
            "exchange_segment": self.exchange_segment,
        }


def resolve_spot_instruments(
    search_results: dict[str, list[dict[str, Any]]],
    symbols: list[str],
) -> dict[str, Instrument]:
    instruments: dict[str, Instrument] = {}
    for symbol in symbols:
        matches = [
            row
            for row in search_results.get(symbol, [])
            if row.get("pExchSeg") == "nse_cm"
            and row.get("pGroup") == "EQ"
            and row.get("pTrdSymbol") == f"{symbol}-EQ"
        ]
        if len(matches) != 1:
            raise RuntimeError(
                f"Expected one NSE equity instrument for {symbol}, found {len(matches)}"
            )
        token = matches[0].get("pSymbol")
        if token is None:
            raise RuntimeError(f"Kotak Neo scrip search returned no token for {symbol}")
        instruments[symbol] = Instrument(symbol, str(token))
    return instruments


# Neo quotes and live feed subscriptions use case-sensitive index names.
INDEX_QUOTE_NAMES = {
    "NIFTY": "Nifty 50",
    "BANKNIFTY": "Nifty Bank",
}


def extract_quote_values(
    response: Any, instruments: dict[str, Instrument]
) -> tuple[dict[str, float], dict[str, float]]:
    if not isinstance(response, list):
        raise RuntimeError(f"Kotak Neo quotes returned an unexpected response: {response!r}")

    by_token = {instrument.token: symbol for symbol, instrument in instruments.items()}
    prices: dict[str, float] = {}
    previous_closes: dict[str, float] = {}
    for quote in response:
        if not isinstance(quote, dict):
            continue
        symbol = by_token.get(str(quote.get("exchange_token", "")))
        if symbol is None:
            continue
        try:
            price = float(quote["ltp"])
            close = float(quote["ohlc"]["close"])
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError(f"Kotak Neo quote is missing valid prices for {symbol}") from exc
        if not math.isfinite(price) or not math.isfinite(close) or price <= 0 or close <= 0:
            raise RuntimeError(f"Kotak Neo returned a non-positive price for {symbol}")
        prices[symbol] = price
        previous_closes[symbol] = close

    missing = sorted(set(instruments) - set(prices))
    if missing:
        raise RuntimeError(f"Kotak Neo did not return quotes for: {', '.join(missing)}")
    return prices, previous_closes


def extract_index_quote_values(
    response: Any,
) -> dict[str, tuple[float, float, float]]:
    if not isinstance(response, list):
        raise RuntimeError(f"Kotak Neo index quotes returned an unexpected response: {response!r}")

    by_quote_name = {
        quote_name: symbol for symbol, quote_name in INDEX_QUOTE_NAMES.items()
    }
    quotes: dict[str, tuple[float, float, float]] = {}
    for quote in response:
        if not isinstance(quote, dict):
            continue
        symbol = by_quote_name.get(str(quote.get("exchange_token", "")))
        if symbol is None:
            continue
        try:
            price = float(quote["ltp"])
            high = float(quote["ohlc"]["high"])
            low = float(quote["ohlc"]["low"])
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError(
                f"Kotak Neo index quote is missing valid OHLC prices for {symbol}"
            ) from exc
        if (
            not all(math.isfinite(value) for value in (price, high, low))
            or price <= 0
            or high <= 0
            or low <= 0
            or high < low
        ):
            raise RuntimeError(f"Kotak Neo returned invalid OHLC prices for {symbol}")
        quotes[symbol] = (price, max(high, price), min(low, price))

    missing = sorted(set(INDEX_QUOTE_NAMES) - set(quotes))
    if missing:
        raise RuntimeError(f"Kotak Neo did not return index quotes for: {', '.join(missing)}")
    return quotes


def extend_index_quote(
    previous: tuple[float, float, float] | None, price: float
) -> tuple[float, float, float]:
    if not math.isfinite(price) or price <= 0:
        raise ValueError("Index LTP must be finite and positive")
    if previous is None:
        return price, price, price
    _, high, low = previous
    return price, max(high, price), min(low, price)
