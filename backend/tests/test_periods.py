"""Calendar periods and time windows."""

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.policy.periods import in_window, period_bounds

IST = ZoneInfo("Asia/Kolkata")


def test_week_starts_monday_midnight_ist():
    start, end = period_bounds(datetime(2026, 12, 9, 21, tzinfo=IST), "week", "Asia/Kolkata")
    assert start == datetime(2026, 12, 7, 0, tzinfo=IST)  # Monday
    assert end == datetime(2026, 12, 14, 0, tzinfo=IST)


def test_sunday_2359_and_monday_0000_are_different_weeks():
    sun = datetime(2026, 12, 13, 23, 59, tzinfo=IST)
    mon = datetime(2026, 12, 14, 0, 0, tzinfo=IST)
    assert period_bounds(sun, "week", "Asia/Kolkata") != period_bounds(mon, "week", "Asia/Kolkata")


def test_utc_input_uses_policy_timezone():
    # 20:00 UTC on Sunday 13 Dec is already 01:30 Monday in India → the NEXT week.
    start, _ = period_bounds(datetime(2026, 12, 13, 20, tzinfo=UTC), "week", "Asia/Kolkata")
    assert start == datetime(2026, 12, 14, 0, tzinfo=IST)


def test_month_rolls_over_year():
    start, end = period_bounds(datetime(2026, 12, 31, 12, tzinfo=IST), "month", "Asia/Kolkata")
    assert (start.month, end.year, end.month, end.day) == (12, 2027, 1, 1)


def test_naive_now_rejected():
    with pytest.raises(ValueError):
        period_bounds(datetime(2026, 12, 9), "day", "Asia/Kolkata")


moments = st.datetimes(
    min_value=datetime(2000, 1, 1), max_value=datetime(2100, 1, 1), timezones=st.just(UTC)
)
zones = st.sampled_from(["Asia/Kolkata", "UTC", "America/New_York", "Europe/London"])


@given(moments, st.sampled_from(["day", "week", "month"]), zones)
def test_now_is_always_inside_its_period(now, period, tz):
    start, end = period_bounds(now, period, tz)
    assert start <= now < end
    local_start = start.astimezone(ZoneInfo(tz))
    assert local_start.time() == time(0)
    if period == "week":
        assert local_start.weekday() == 0  # Monday
    if period == "month":
        assert local_start.day == 1


@given(moments, zones)
def test_consecutive_weeks_touch_without_gaps(now, tz):
    _, end = period_bounds(now, "week", tz)
    next_start, _ = period_bounds(end + timedelta(microseconds=1), "week", tz)
    assert next_start == end


@pytest.mark.parametrize(
    "t, start, end, inside",
    [
        ("00:00", "00:00", "06:00", True),
        ("06:00", "00:00", "06:00", False),
        ("23:30", "22:00", "02:00", True),
        ("01:59", "22:00", "02:00", True),
        ("02:00", "22:00", "02:00", False),
        ("21:59", "22:00", "02:00", False),
    ],
)
def test_in_window(t, start, end, inside):
    def p(s):
        return time.fromisoformat(s)

    assert in_window(p(t), p(start), p(end)) is inside
