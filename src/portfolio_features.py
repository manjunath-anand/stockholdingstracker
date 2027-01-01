from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite
from typing import Any, Sequence


_STREAK_FIELDS = (
    "positive_duration",
    "negative_duration",
    "profit_increasing_duration",
    "profit_decreasing_duration",
)

_PROFIT_METRIC_FIELDS = (
    "profit_level_ratio",
    "profit_positive_streak_min",
    "profit_positive_ratio_15m",
    "profit_slope_3m",
    "profit_growth_consistency_3m",
    "profit_slope_10m",
    "profit_growth_consistency_10m",
    "profit_trend_r2_10m",
)


@dataclass(frozen=True)
class PortfolioProfitObservation:
    timestamp: datetime
    profit: float | None
    portfolio_reference_value: float | None


def calculate_streaks(
    timestamp: datetime,
    profit_total: float | None,
    history: list[dict[str, Any]],
) -> dict[str, float | None]:
    if profit_total is None or not isfinite(profit_total):
        return {field: None for field in _STREAK_FIELDS}

    previous = history[-1] if history else None
    before_previous = history[-2] if len(history) > 1 else None
    elapsed_minutes = 0.0
    if previous is not None:
        previous_time = datetime.fromisoformat(previous["timestamp"])
        elapsed_minutes = max(
            0.0, (timestamp - previous_time).total_seconds() / 60
        )

    previous_profit = (
        float(previous["profit_total"])
        if previous is not None and previous.get("profit_total") is not None
        else None
    )
    previous_positive = float(previous.get("positive_duration") or 0.0) if previous else 0.0
    previous_negative = float(previous.get("negative_duration") or 0.0) if previous else 0.0
    previous_increasing = (
        float(previous.get("profit_increasing_duration") or 0.0)
        if previous
        else 0.0
    )
    previous_decreasing = (
        float(previous.get("profit_decreasing_duration") or 0.0)
        if previous
        else 0.0
    )

    positive = 0.0
    negative = 0.0
    increasing = 0.0
    decreasing = 0.0
    if profit_total > 0:
        positive = (
            previous_positive + elapsed_minutes
            if previous_profit is not None and previous_profit > 0
            else 0.0
        )
    elif profit_total < 0:
        negative = (
            previous_negative + elapsed_minutes
            if previous_profit is not None and previous_profit < 0
            else 0.0
        )

    if previous_profit is not None:
        current_change = profit_total - previous_profit
        previous_change = None
        if before_previous is not None and before_previous.get("profit_total") is not None:
            previous_change = previous_profit - float(before_previous["profit_total"])
        if current_change > 0:
            increasing = (
                previous_increasing + elapsed_minutes
                if previous_change is not None and previous_change > 0
                else elapsed_minutes
            )
        elif current_change < 0:
            decreasing = (
                previous_decreasing + elapsed_minutes
                if previous_change is not None and previous_change < 0
                else elapsed_minutes
            )

    return {
        "positive_duration": positive,
        "negative_duration": negative,
        "profit_increasing_duration": increasing,
        "profit_decreasing_duration": decreasing,
    }


def calculate_profit_metrics(
    history: Sequence[PortfolioProfitObservation],
    current: PortfolioProfitObservation,
) -> dict[str, float | None]:
    metrics: dict[str, float | None] = {
        field: None for field in _PROFIT_METRIC_FIELDS
    }
    profit = current.profit
    reference_value = current.portfolio_reference_value
    if (
        profit is not None
        and isfinite(profit)
        and reference_value is not None
        and isfinite(reference_value)
        and reference_value > 0
    ):
        metrics["profit_level_ratio"] = profit / reference_value

    observations_by_time = {
        observation.timestamp: observation
        for observation in (*history, current)
    }
    if profit is not None and isfinite(profit):
        if profit <= 0:
            metrics["profit_positive_streak_min"] = 0.0
        else:
            ordered_observations = sorted(
                (observation for observation in (*history, current)),
                key=lambda observation: observation.timestamp,
            )
            streak = 0.0
            for index in range(len(ordered_observations) - 1, 0, -1):
                newer = ordered_observations[index]
                older = ordered_observations[index - 1]
                if (
                    newer.profit is None
                    or not isfinite(newer.profit)
                    or newer.profit <= 0
                    or older.profit is None
                    or not isfinite(older.profit)
                    or older.profit <= 0
                ):
                    break
                elapsed_minutes = (
                    newer.timestamp - older.timestamp
                ).total_seconds() / 60
                streak += max(0.0, elapsed_minutes)
            metrics["profit_positive_streak_min"] = float(streak)

    positive_window = [
        observations_by_time.get(
            current.timestamp - timedelta(minutes=minutes_ago)
        )
        for minutes_ago in range(14, -1, -1)
    ]
    if all(observation is not None for observation in positive_window):
        metrics["profit_positive_ratio_15m"] = sum(
            observation.profit is not None
            and isfinite(observation.profit)
            and observation.profit > 0
            for observation in positive_window
            if observation is not None
        ) / 15.0

    for window_minutes, slope_field, consistency_field in (
        (3, "profit_slope_3m", "profit_growth_consistency_3m"),
        (10, "profit_slope_10m", "profit_growth_consistency_10m"),
    ):
        trend_window = [
            observations_by_time.get(
                current.timestamp - timedelta(minutes=minutes_ago)
            )
            for minutes_ago in range(window_minutes, -1, -1)
        ]
        if not all(observation is not None for observation in trend_window):
            continue
        points = [
            observation
            for observation in trend_window
            if observation is not None
        ]
        changes = [
            points[index].profit is not None
            and points[index + 1].profit is not None
            and isfinite(points[index].profit)
            and isfinite(points[index + 1].profit)
            and points[index + 1].profit > points[index].profit
            for index in range(len(points) - 1)
        ]
        metrics[consistency_field] = (
            sum(changes) / float(window_minutes)
        )

        profits = [observation.profit for observation in points]
        if all(profit is not None and isfinite(profit) for profit in profits):
            point_count = window_minutes + 1
            x_values = list(range(point_count))
            y_values = [float(profit) for profit in profits if profit is not None]
            x_mean = window_minutes / 2.0
            y_mean = sum(y_values) / point_count
            sum_x_squared = sum(
                (x_value - x_mean) ** 2 for x_value in x_values
            )
            covariance = sum(
                (x_value - x_mean) * (y_value - y_mean)
                for x_value, y_value in zip(x_values, y_values)
            )
            slope = covariance / sum_x_squared
            if (
                reference_value is not None
                and isfinite(reference_value)
                and reference_value > 0
            ):
                metrics[slope_field] = slope / reference_value

    trend_window = [
        observations_by_time.get(
            current.timestamp - timedelta(minutes=minutes_ago)
        )
        for minutes_ago in range(10, -1, -1)
    ]
    if all(observation is not None for observation in trend_window):
        points = [
            observation
            for observation in trend_window
            if observation is not None
        ]
        profits = [observation.profit for observation in points]
        if all(profit is not None and isfinite(profit) for profit in profits):
            x_values = list(range(11))
            y_values = [float(profit) for profit in profits if profit is not None]
            x_mean = 5.0
            y_mean = sum(y_values) / 11.0
            sum_x_squared = sum((x_value - x_mean) ** 2 for x_value in x_values)
            sum_y_squared = sum((y_value - y_mean) ** 2 for y_value in y_values)
            covariance = sum(
                (x_value - x_mean) * (y_value - y_mean)
                for x_value, y_value in zip(x_values, y_values)
            )
            slope = covariance / sum_x_squared
            if (
                reference_value is not None
                and isfinite(reference_value)
                and reference_value > 0
            ):
                metrics["profit_slope_10m"] = slope / reference_value
            if sum_y_squared > 1e-12:
                metrics["profit_trend_r2_10m"] = min(
                    1.0,
                    covariance * covariance
                    / (sum_x_squared * sum_y_squared),
                )

    return metrics
