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
