from __future__ import annotations

from datetime import datetime, time, timedelta

from zoneinfo import ZoneInfo

INDIA_TIMEZONE = ZoneInfo("Asia/Kolkata")
APP_START = time(9, 0)
APP_END = time(16, 0)
MARKET_START = time(9, 15)
MARKET_END = time(15, 0)


def is_app_available(now: datetime | None = None) -> bool:
    local_now = (now or datetime.now(INDIA_TIMEZONE)).astimezone(INDIA_TIMEZONE)
    local_time = local_now.time().replace(tzinfo=None)
    return APP_START <= local_time < APP_END


def current_thirty_second_slot(now: datetime) -> datetime | None:
    local_now = now.astimezone(INDIA_TIMEZONE)
    if local_now.weekday() >= 5:
        return None
    if not MARKET_START <= local_now.time().replace(tzinfo=None) < MARKET_END:
        return None
    return local_now.replace(second=(local_now.second // 30) * 30, microsecond=0)


def is_observation_slot(timestamp: datetime, interval_seconds: int) -> bool:
    seconds_since_midnight = (
        timestamp.hour * 60 + timestamp.minute
    ) * 60 + timestamp.second
    return seconds_since_midnight % interval_seconds == 0


def observation_interval_start(
    timestamp: datetime, interval_seconds: int
) -> datetime:
    local_timestamp = timestamp.astimezone(INDIA_TIMEZONE)
    seconds_since_midnight = (
        local_timestamp.hour * 60 + local_timestamp.minute
    ) * 60 + local_timestamp.second
    interval_offset = seconds_since_midnight // interval_seconds * interval_seconds
    midnight = local_timestamp.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight + timedelta(seconds=interval_offset)
