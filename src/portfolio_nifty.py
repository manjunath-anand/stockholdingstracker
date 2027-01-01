from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from math import isfinite
from statistics import fmean
from typing import Iterable, Sequence


EPSILON = 1e-9
ADX_PERIOD = 14
EMA_FAST_PERIOD = 12
EMA_SLOW_PERIOD = 26
SLOPE_WINDOW = 15
ONE_MINUTE = timedelta(minutes=1)
FIVE_MINUTES = timedelta(minutes=5)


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


@dataclass(frozen=True)
class _DirectionalIndicators:
    adx: float | None
    plus_di: float | None
    minus_di: float | None

    @property
    def di_spread(self) -> float | None:
        if self.plus_di is None or self.minus_di is None:
            return None
        return self.plus_di - self.minus_di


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


def _aggregate_one_minute_candles(
    timed_bars: Sequence[tuple[datetime, MarketBar]],
    session_open: datetime,
    sampling_interval_seconds: int,
) -> list[tuple[datetime, MarketBar]]:
    if (
        sampling_interval_seconds <= 0
        or sampling_interval_seconds > 60
        or 60 % sampling_interval_seconds != 0
    ):
        return []

    samples_per_minute = 60 // sampling_interval_seconds
    grouped: dict[datetime, dict[datetime, MarketBar]] = {}
    for timestamp, bar in timed_bars:
        candle_start = (timestamp - timedelta(microseconds=1)).replace(
            second=0, microsecond=0
        )
        if candle_start < session_open:
            continue
        grouped.setdefault(candle_start, {})[timestamp] = bar

    candles: list[tuple[datetime, MarketBar]] = []
    for candle_start, samples in sorted(grouped.items()):
        expected_timestamps = [
            candle_start
            + timedelta(seconds=sampling_interval_seconds * index)
            for index in range(1, samples_per_minute + 1)
        ]
        if any(timestamp not in samples for timestamp in expected_timestamps):
            continue
        minute_bars = [samples[timestamp] for timestamp in expected_timestamps]
        if not all(
            _finite(value)
            for bar in minute_bars
            for value in (bar.nifty_ltp, bar.nifty_high, bar.nifty_low)
        ):
            continue
        candles.append(
            (
                candle_start + ONE_MINUTE,
                MarketBar(
                    nifty_ltp=minute_bars[-1].nifty_ltp,
                    nifty_high=max(float(bar.nifty_high) for bar in minute_bars),
                    nifty_low=min(float(bar.nifty_low) for bar in minute_bars),
                ),
            )
        )
    return candles


def _aggregate_five_minute_candles(
    one_minute_candles: Sequence[tuple[datetime, MarketBar]],
    session_open: datetime,
) -> list[tuple[datetime, MarketBar]]:
    candles_by_end = dict(one_minute_candles)
    group_starts = {
        session_open
        + timedelta(
            minutes=(
                int((timestamp - ONE_MINUTE - session_open).total_seconds() // 60)
                // 5
            )
            * 5
        )
        for timestamp, _ in one_minute_candles
    }

    candles: list[tuple[datetime, MarketBar]] = []
    for group_start in sorted(group_starts):
        expected_ends = [
            group_start + timedelta(minutes=minute)
            for minute in range(1, 6)
        ]
        minute_bars = [candles_by_end.get(timestamp) for timestamp in expected_ends]
        if any(bar is None for bar in minute_bars):
            continue
        complete_bars = [bar for bar in minute_bars if bar is not None]
        candles.append(
            (
                group_start + FIVE_MINUTES,
                MarketBar(
                    nifty_ltp=complete_bars[-1].nifty_ltp,
                    nifty_high=max(
                        float(bar.nifty_high) for bar in complete_bars
                    ),
                    nifty_low=min(float(bar.nifty_low) for bar in complete_bars),
                ),
            )
        )
    return candles


def _directional_indicator_segment(
    bars: Sequence[MarketBar],
) -> list[_DirectionalIndicators]:
    empty = _DirectionalIndicators(None, None, None)
    indicators = [empty for _ in bars]
    if len(bars) < ADX_PERIOD + 1:
        return indicators

    true_ranges: list[float] = []
    positive_moves: list[float] = []
    negative_moves: list[float] = []
    for previous, current in zip(bars, bars[1:]):
        if not all(
            _finite(value)
            for value in (
                previous.nifty_ltp,
                previous.nifty_high,
                previous.nifty_low,
                current.nifty_high,
                current.nifty_low,
            )
        ):
            return [empty for _ in bars]
        assert previous.nifty_ltp is not None
        assert previous.nifty_high is not None
        assert previous.nifty_low is not None
        assert current.nifty_high is not None
        assert current.nifty_low is not None

        upward = current.nifty_high - previous.nifty_high
        downward = previous.nifty_low - current.nifty_low
        positive_moves.append(
            upward if upward > downward and upward > 0 else 0.0
        )
        negative_moves.append(
            downward if downward > upward and downward > 0 else 0.0
        )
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
    dx_values: list[float | None] = [None] * len(true_ranges)
    for index, (atr, positive, negative) in enumerate(
        zip(atr_values, positive_values, negative_values)
    ):
        if atr is None or positive is None or negative is None:
            continue
        if atr <= EPSILON:
            plus_di = 0.0
            minus_di = 0.0
        else:
            plus_di = 100.0 * positive / atr
            minus_di = 100.0 * negative / atr
        di_total = plus_di + minus_di
        dx_values[index] = (
            100.0 * abs(plus_di - minus_di) / di_total
            if di_total > EPSILON
            else 0.0
        )
        indicators[index + 1] = _DirectionalIndicators(
            None, plus_di, minus_di
        )

    first_dx = next(
        (index for index, value in enumerate(dx_values) if value is not None),
        None,
    )
    if first_dx is None:
        return indicators
    dx_window: list[float] = []
    current_adx: float | None = None
    for index in range(first_dx, len(dx_values)):
        dx = dx_values[index]
        if dx is None:
            continue
        if current_adx is None:
            dx_window.append(dx)
            if len(dx_window) < ADX_PERIOD:
                continue
            current_adx = fmean(dx_window)
        else:
            current_adx = (
                current_adx * (ADX_PERIOD - 1) + dx
            ) / ADX_PERIOD
        current = indicators[index + 1]
        indicators[index + 1] = _DirectionalIndicators(
            current_adx, current.plus_di, current.minus_di
        )
    return indicators


def _directional_indicator_series(
    candles: Sequence[tuple[datetime, MarketBar]],
    interval: timedelta,
) -> dict[datetime, _DirectionalIndicators]:
    results: dict[datetime, _DirectionalIndicators] = {}
    segment: list[tuple[datetime, MarketBar]] = []
    for timestamp, bar in candles:
        if segment and timestamp - segment[-1][0] != interval:
            indicators = _directional_indicator_segment(
                [segment_bar for _, segment_bar in segment]
            )
            results.update(
                (segment_timestamp, indicator)
                for (segment_timestamp, _), indicator in zip(segment, indicators)
            )
            segment = []
        segment.append((timestamp, bar))
    if segment:
        indicators = _directional_indicator_segment(
            [segment_bar for _, segment_bar in segment]
        )
        results.update(
            (segment_timestamp, indicator)
            for (segment_timestamp, _), indicator in zip(segment, indicators)
        )
    return results


def calculate_directional_features(
    timed_bars: Sequence[tuple[datetime, MarketBar]],
    current_timestamp: datetime,
    session_open: datetime,
    sampling_interval_seconds: int = 60,
) -> dict[str, float | None]:
    """Calculate completed-candle directional features as of the sample timestamp."""
    features: dict[str, float | None] = {
        "adx_14_1m": None,
        "plus_di_14_1m": None,
        "minus_di_14_1m": None,
        "di_spread_1m": None,
        "adx_14_5m": None,
        "plus_di_14_5m": None,
        "minus_di_14_5m": None,
        "di_spread_5m": None,
        "di_spread_change_3m": None,
        "adx_change_3m": None,
    }
    one_minute_candles = _aggregate_one_minute_candles(
        timed_bars, session_open, sampling_interval_seconds
    )
    one_minute_indicators = _directional_indicator_series(
        one_minute_candles, ONE_MINUTE
    )
    one_minute_as_of = [
        timestamp
        for timestamp in one_minute_indicators
        if timestamp <= current_timestamp
    ]
    if one_minute_as_of:
        latest_one_minute_timestamp = max(one_minute_as_of)
        latest_one_minute = one_minute_indicators[latest_one_minute_timestamp]
        features.update(
            {
                "adx_14_1m": latest_one_minute.adx,
                "plus_di_14_1m": latest_one_minute.plus_di,
                "minus_di_14_1m": latest_one_minute.minus_di,
                "di_spread_1m": latest_one_minute.di_spread,
            }
        )
        previous_three_minute = one_minute_indicators.get(
            latest_one_minute_timestamp - timedelta(minutes=3)
        )
        if (
            previous_three_minute is not None
            and latest_one_minute.di_spread is not None
            and previous_three_minute.di_spread is not None
        ):
            features["di_spread_change_3m"] = (
                latest_one_minute.di_spread - previous_three_minute.di_spread
            )
        if (
            previous_three_minute is not None
            and latest_one_minute.adx is not None
            and previous_three_minute.adx is not None
        ):
            features["adx_change_3m"] = (
                latest_one_minute.adx - previous_three_minute.adx
            )

    five_minute_candles = _aggregate_five_minute_candles(
        one_minute_candles, session_open
    )
    five_minute_indicators = _directional_indicator_series(
        five_minute_candles, FIVE_MINUTES
    )
    five_minute_as_of = [
        timestamp
        for timestamp in five_minute_indicators
        if timestamp <= current_timestamp
    ]
    if five_minute_as_of:
        latest_five_minute = five_minute_indicators[max(five_minute_as_of)]
        features.update(
            {
                "adx_14_5m": latest_five_minute.adx,
                "plus_di_14_5m": latest_five_minute.plus_di,
                "minus_di_14_5m": latest_five_minute.minus_di,
                "di_spread_5m": latest_five_minute.di_spread,
            }
        )
    return features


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
