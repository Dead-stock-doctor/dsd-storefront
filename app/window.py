"""When businesses may order: 5 to 6 in the morning and 10 to 11 at night, every day.

These are real hours in the store's time zone, not simulated ones: real people have to be there, and the simulated
clock jumps from 22:00 to 08:00. A manager can open a window by hand for an hour, for a demonstration.
"""
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from .models import DemoWindow
from .settings import settings

HOURS = {"morning": (5, 6), "night": (22, 23)}
DEMO_LASTS = timedelta(hours=1)
ZONE = ZoneInfo(settings.store_timezone)


@dataclass(frozen=True)
class Window:
    slot: str | None  # None: closed
    slot_id: str | None  # one per window, so a price agreed tonight is not valid tomorrow
    closes_at: datetime | None
    next_slot: str
    next_opens_at: datetime
    is_demo: bool = False


def _next(now: datetime) -> tuple[str, datetime]:
    starts = [(slot, datetime.combine(now.date() + timedelta(days=d), time(first), ZONE))
              for d in (0, 1) for slot, (first, _) in HOURS.items()]
    return min((s for s in starts if s[1] > now), key=lambda s: s[1])


def at(now: datetime, demo: DemoWindow | None) -> Window:
    now = now.astimezone(ZONE)
    next_slot, next_opens = _next(now)
    if demo and now < demo.closes_at:
        return Window(demo.slot, f"demo-{demo.opened_at:%Y%m%d%H%M%S}-{demo.slot}", demo.closes_at, next_slot,
                      next_opens, is_demo=True)
    for slot, (first, last) in HOURS.items():
        if first <= now.hour < last:
            return Window(slot, f"{now:%Y%m%d}-{slot}", datetime.combine(now.date(), time(last), ZONE), next_slot,
                          next_opens)
    return Window(None, None, None, next_slot, next_opens)
