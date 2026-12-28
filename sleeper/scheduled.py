"""The scheduled sweep, when another one holds the lock at its time. A sweep started by hand and the
look between sweeps (``fresh.py``) are refused at once then; this one waits its turn and runs, since
the next is hours away."""

import datetime as dt
import logging
import time
from collections.abc import Callable

from fieldkit import notify, scheduler

from .config import Settings
from .db import DB

log = logging.getLogger(__name__)
LONGEST = 3600.0  # seconds to wait; any sweep of a few cards, and most full ones, end well before
EVERY = 5.0  # seconds between tries


def patience(expr: str, tz: str, now: dt.datetime | None = None) -> float:
    """Seconds to wait for the lock: at most a quarter of the time to the next scheduled sweep."""
    now = now or dt.datetime.now(dt.timezone.utc)
    gap = scheduler.next_time(expr, tz, now).timestamp() - now.timestamp()
    return min(LONGEST, gap / 4)


def run(db: DB, s: Settings, job: Callable[[str], bool]) -> None:
    """Sweep as soon as the lock is free. ``job`` takes the lock itself and is False when refused,
    so two sweeps never overlap. It runs on the scheduler's own thread, which works out the next
    time only once this returns, so no second scheduled sweep waits behind this one."""
    wait = patience(s.schedule, s.common.timezone)
    until = time.monotonic() + wait
    while not job("schedule"):
        if time.monotonic() >= until:
            break
        time.sleep(EVERY)
    else:
        return
    why = f"Another sweep was still running after {wait / 60:.0f} minutes"
    log.error("Scheduled sweep not started: %s", why)
    # No row in the ledger: it would be newer than the sweep still running, and the summary and
    # Put back both take the newest row for the last sweep.
    notify.failed(db, s.common, why, noun="sweep", open="runs")
