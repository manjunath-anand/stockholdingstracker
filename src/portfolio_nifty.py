from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from math import isfinite
from statistics import fmean
from typing import Iterable, Sequence


EPSILON = 1e-9
ADX_PERIOD = 14
EMA_FAST_PERIOD = 12
EMA_SLOW_PERIOD = 26
SLOPE_WINDOW = 15


def index_symbol_for_portfolio(portfolio_id: str) -> str:
    return "BANKNIFTY" if portfolio_id.strip().upper() == "BANKNIFTY" else "NIFTY"


@dataclass(frozen=True)
class PortfolioNiftyInput:
    ts_ist: datetime
    portfolio_id: str
    session_date: date
    profit: float | None = None
    portfolio_ref_value: float | None = None
    nifty_ltp: float | None = None
    nifty_high: float | None = None
    nifty_low: float | None = None
    vwap: float | None = None


@dataclass(frozen=True)
class PositionExposure:
    quantity: float
    price: float
    multiplier: float = 1.0
    delta: float | None = 1.0


@dataclass(frozen=True)
class MarketBar:
    nifty_ltp: float | None
    nifty_high: float | None
    nifty_low: float | None
    vwap: float | None = None


def _finite(value: float | None) -> bool:
    return value is not None and isfinite(value)


def safe_divide(numerator: float, denominator: float) -> float | None:
    if not isfinite(numerator) or not isfinite(denominator):
        return None
    if abs(denominator) <= EPSILON:
        return None
    return numerator / denominator


def calculate_cash_flow_delta(
    current_cash_flow: float | None, previous_cash_flow: float | None
) -> float | None:
    if not _finite(current_cash_flow) or not _finite(previous_cash_flow):
        return None
    return current_cash_flow - previous_cash_flow


def calculate_exposures(
    positions: Iterable[PositionExposure],
) -> tuple[float, float | None]:
    gross_exposure = 0.0
    net_delta_exposure = 0.0
    complete_delta = True
    for position in positions:
        values = (position.quantity, position.price, position.multiplier)
        if not all(isfinite(value) for value in values):
            raise ValueError("Position quantity, price, and multiplier must be finite")
        gross_exposure += abs(
            position.quantity * position.price * position.multiplier
        )
        if not _finite(position.delta):
            complete_delta = False
        else:
            net_delta_exposure += (
                position.quantity * float(position.delta) * position.multiplier
            )
    return gross_exposure, net_delta_exposure if complete_delta else None


def _true_ranges(bars: Sequence[MarketBar]) -> list[float]:
    ranges: list[float] = []
    for previous, current in zip(bars, bars[1:]):
        if not all(
            _finite(value)
            for value in (
                previous.nifty_ltp,
                current.nifty_high,
                current.nifty_low,
            )
        ):
            return []
        assert previous.nifty_ltp is not None
        assert current.nifty_high is not None
        assert current.nifty_low is not None
        ranges.append(
            max(
                current.nifty_high - current.nifty_low,
                abs(current.nifty_high - previous.nifty_ltp),
                abs(current.nifty_low - previous.nifty_ltp),
            )
        )
    return ranges


def _wilder_rma(values: Sequence[float], period: int) -> list[float | None]:
    result: list[float | None] = [None] * len(values)
    if len(values) < period:
        return result
    current = fmean(values[:period])
    result[period - 1] = current
    for index in range(period, len(values)):
        current = (current * (period - 1) + values[index]) / period
        result[index] = current
    return result


def _ema(values: Sequence[float], period: int) -> float | None:
    if len(values) < period:
        return None
    alpha = 2.0 / (period + 1)
    current = values[0]
    for value in values[1:]:
        current = alpha * value + (1 - alpha) * current
    return current


def _ols_slope(values: Sequence[float], window: int) -> float | None:
    if len(values) < window:
        return None
    selected = values[-window:]
    x_mean = (window - 1) / 2
    y_mean = fmean(selected)
    denominator = sum((index - x_mean) ** 2 for index in range(window))
    if denominator <= EPSILON:
        return None
    return sum(
        (index - x_mean) * (value - y_mean)
        for index, value in enumerate(selected)
    ) / denominator


def _adx(bars: Sequence[MarketBar]) -> float | None:
    if len(bars) < ADX_PERIOD + 1:
        return None
    true_ranges: list[float] = []
    positive_moves: list[float] = []
    negative_moves: list[float] = []
    for previous, current in zip(bars, bars[1:]):
        if not all(
            _finite(value)
            for value in (
                previous.nifty_high,
                previous.nifty_low,
                previous.nifty_ltp,
                current.nifty_high,
                current.nifty_low,
            )
        ):
            return None
        assert previous.nifty_high is not None
        assert previous.nifty_low is not None
        assert previous.nifty_ltp is not None
        assert current.nifty_high is not None
        assert current.nifty_low is not None

        upward = current.nifty_high - previous.nifty_high
        downward = previous.nifty_low - current.nifty_low
        positive_moves.append(upward if upward > downward and upward > 0 else 0.0)
        negative_moves.append(downward if downward > upward and downward > 0 else 0.0)
        true_ranges.append(
            max(
                current.nifty_high - current.nifty_low,
                abs(current.nifty_high - previous.nifty_ltp),
                abs(current.nifty_low - previous.nifty_ltp),
            )
        )

    atr_values = _wilder_rma(true_ranges, ADX_PERIOD)
    positive_values = _wilder_rma(positive_moves, ADX_PERIOD)
    negative_values = _wilder_rma(negative_moves, ADX_PERIOD)
    dx_values: list[float] = []
    for atr, positive, negative in zip(
        atr_values, positive_values, negative_values
    ):
        if atr is None or positive is None or negative is None or atr <= EPSILON:
            continue
        positive_di = 100.0 * positive / atr
        negative_di = 100.0 * negative / atr
        total_di = positive_di + negative_di
        if total_di <= EPSILON:
            continue
        dx_values.append(100.0 * abs(positive_di - negative_di) / total_di)
    if len(dx_values) < ADX_PERIOD:
        return None
    return _wilder_rma(dx_values, ADX_PERIOD)[-1]


def calculate_nifty_indicators(
    history: Sequence[MarketBar], current: MarketBar
) -> dict[str, float | None]:
    bars = [*history, current]
    closes = [bar.nifty_ltp for bar in bars]
    usable_closes = (
        [float(value) for value in closes if _finite(value)]
        if all(_finite(value) for value in closes)
        else []
    )
    atr_values = _wilder_rma(_true_ranges(bars), ADX_PERIOD)
    atr_14 = atr_values[-1] if atr_values else None
    ema_fast = _ema(usable_closes, EMA_FAST_PERIOD)
    ema_slow = _ema(usable_closes, EMA_SLOW_PERIOD)
    ema_spread = (
        safe_divide(ema_fast - ema_slow, atr_14)
        if ema_fast is not None and ema_slow is not None and atr_14 is not None
        else None
    )
    vwap_dist = (
        safe_divide(current.nifty_ltp - current.vwap, atr_14)
        if _finite(current.nifty_ltp)
        and _finite(current.vwap)
        and atr_14 is not None
        else None
    )
    slope = _ols_slope(usable_closes, SLOPE_WINDOW) if usable_closes else None
    slope_atr = (
        safe_divide(slope, atr_14)
        if slope is not None and atr_14 is not None
        else None
    )
    return {
        "atr_14": atr_14,
        "ema_fast_slow_spread_atr": ema_spread,
        "vwap_dist_atr": vwap_dist,
        "trend_slope_atr": slope_atr,
        "adx_14": _adx(bars),
    }
