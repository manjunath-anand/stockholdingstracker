from __future__ import annotations

from datetime import datetime, time

from zoneinfo import ZoneInfo

INDIA_TIMEZONE = ZoneInfo("Asia/Kolkata")
MARKET_START = time(9, 0)
MARKET_END = time(15, 0)


def current_five_minute_slot(now: datetime) -> datetime | None:
    local_now = now.astimezone(INDIA_TIMEZONE)
    if local_now.weekday() >= 5:
        return None
    if not MARKET_START <= local_now.time().replace(tzinfo=None) < MARKET_END:
        return None
    if local_now.minute % 5 != 0:
        return None
    return local_now.replace(second=0, microsecond=0)
