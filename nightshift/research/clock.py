"""Research dates in one fixed timezone, America/New_York, so a rerun on another day or machine puts every token,
trade and night in the same day, week and hour (the re-audit: dates must not depend on when the code runs)."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/New_York")


def at(y: int, m: int, d: int) -> float:
    """Midnight at the start of that day, New York time, as unix seconds."""
    return datetime(y, m, d, tzinfo=TZ).timestamp()


def local(t: float) -> datetime:
    return datetime.fromtimestamp(t, TZ)


def day(t: float) -> str:
    return local(t).strftime("%Y-%m-%d")


def week(t: float) -> str:
    return local(t).strftime("%Y-W%W")


def in_hours(spec: str, t: float) -> bool:
    """Is t inside "start-end" New York hours (may wrap past midnight)? Empty spec = always."""
    if not spec:
        return True
    a, _, b = str(spec).partition("-")
    start, end = int(a), int(b)
    h = local(t).hour
    return start <= h < end if start < end else (h >= start or h < end)
