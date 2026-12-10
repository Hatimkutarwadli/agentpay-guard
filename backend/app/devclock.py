"""A clock that can be moved forward, for demos only (decided 2026-12-10, Phase 4 decision C).

The SPEC demo has "₹120 at 1 am → blocked". Instead of waiting until 1 am, the owner can shift
the app's clock in DEV: `POST /admin/dev/clock {"at_local": "01:00"}`. Everything that reads the
time (policy windows, approval expiry, the worker) reads it from this one clock, so the whole
app moves together. Outside APP_ENV=dev this doesn't exist: the endpoint returns 404 and a
non-zero DEV_CLOCK_OFFSET_MINUTES setting refuses to start.
"""

from collections.abc import Callable
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo


class OffsetClock:
    def __init__(self, base: Callable[[], datetime], offset: timedelta = timedelta()):
        self._base = base
        self.offset = offset

    def __call__(self) -> datetime:
        return self._base() + self.offset

    def jump_to_local(self, at: time, tz: str) -> None:
        """Move so that 'now' is the next `at` (local time in `tz`), e.g. the next 01:00 IST."""
        real = self._base()
        local = real.astimezone(ZoneInfo(tz))
        target = local.replace(hour=at.hour, minute=at.minute, second=0, microsecond=0)
        if target <= local:
            target += timedelta(days=1)
        self.offset = target - local
