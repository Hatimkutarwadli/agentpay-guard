"""Calendar periods and time windows. Pure functions, no I/O."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo


def period_bounds(now: datetime, period: str, tz: str) -> tuple[datetime, datetime]:
    """[start, end) of the calendar day/week/month containing `now`, in timezone `tz`.

    Weeks start Monday 00:00. Calendar periods (not rolling windows) so a person can read
    them: "₹180 left this week" resets at a moment they can predict.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    zone = ZoneInfo(tz)
    local = now.astimezone(zone)
    today = local.date()
    if period == "day":
        start_day, end_day = today, today + timedelta(days=1)
    elif period == "week":
        start_day = today - timedelta(days=today.weekday())  # Monday
        end_day = start_day + timedelta(days=7)
    elif period == "month":
        start_day = today.replace(day=1)
        end_day = _first_of_next_month(start_day)
    else:
        raise ValueError(f"unknown period {period!r}")
    return _midnight(start_day, zone), _midnight(end_day, zone)


def _first_of_next_month(d: date) -> date:
    return date(d.year + 1, 1, 1) if d.month == 12 else date(d.year, d.month + 1, 1)


def _midnight(d: date, zone: ZoneInfo) -> datetime:
    return datetime.combine(d, time(0), tzinfo=zone)


def in_window(t: time, start: time, end: time) -> bool:
    """Is local clock time `t` inside [start, end)? Handles windows that cross midnight:
    22:00→02:00 contains 23:30 and 01:00 but not 02:00 or 12:00."""
    if start < end:
        return start <= t < end
    return t >= start or t < end
