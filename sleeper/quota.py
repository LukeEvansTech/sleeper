"""How many eBay calls are left today. eBay allows the app a fixed number a day; once they are
gone every search is refused until its count starts again, so the page says so before a full
sweep is started by hand and ``/metrics`` carries the number for an alert."""

import datetime as dt
import math
import time

from fieldkit import runs, scheduler

from . import match, outcomes
from .config import Settings
from .db import DB
from .ebay_api import BrowseAPI

# shortcut: a count read just before eBay starts it again refuses Run now for up to ten minutes
# more, upgrade if that is ever met
MINUTES = 10  # eBay is asked this often at most


class _Seen:  # pylint: disable=too-few-public-methods
    at = 0.0
    got: tuple[int, str] = (-1, "")  # -1: eBay has not said


def left(s: Settings, fresh: bool = False) -> tuple[int, str]:
    """(calls left, when the count starts again); -1 calls with no keyset or no answer."""
    if not s.ebay_api:
        return -1, ""
    if fresh or time.monotonic() - _Seen.at > MINUTES * 60 or not _Seen.at:
        _Seen.got = BrowseAPI(s.ebay_client_id, s.ebay_client_secret, tries=1).left() or (-1, "")
        _Seen.at = time.monotonic()
    return _Seen.got


def last() -> int:
    """The count as last read, without asking eBay: /metrics must answer at once. -1: not read."""
    return _Seen.got[0]


PHOTO_CALLS = 25
SPARE = 150  # retries, a stale balance and following up the finds of a newest-first search
PAGES = 4  # one newest-first page per game
MOST = 24 * 60  # sweeps counted ahead: one a minute for a day, about 20 ms of work


def forecast(db: DB, s: Settings, now: dt.datetime, reset: str) -> tuple[int, int | None, int]:
    """Estimate a full sweep, the number due before eBay resets, and hours left (rounded up).
    The number is None when more than ``MOST`` are due: no reserve is known to be enough then."""
    searches = {match.live_url(kind, q) for w in db.watched() for kind, q in match.searches(w)}
    # Shared searches count once. Allow a third more for pagination, then every outcome and photo.
    cost = math.ceil(len(searches) * 4 / 3) + outcomes.MAX_CHECKS + PHOTO_CALLS
    try:
        end = dt.datetime.fromisoformat(reset)
        if end.tzinfo is None or end <= now:
            raise ValueError
    except ValueError:
        # A missing or stale reset must never be interpreted as zero sweeps left.
        end = now + dt.timedelta(days=1)
    hours = math.ceil((end - now).total_seconds() / 3600)
    when = now
    for count in range(MOST + 1):
        when = scheduler.next_time(s.schedule, s.common.timezone, when)
        if when >= end:
            return cost, count, hours
    return cost, None, hours


def optional(
    db: DB, s: Settings, *, regional: bool = False, now: dt.datetime | None = None
) -> bool:
    """Leave each scheduled sweep room before spending on new slabs or regional offers."""
    if runs.busy(db):
        return False
    calls, reset = left(s)
    if calls < 0:
        return not s.ebay_api and not regional
    now = now or dt.datetime.now(dt.timezone.utc)
    cost, count, hours = forecast(db, s, now, reset)
    if count is None:
        return False
    free = calls - cost * count - SPARE
    # Keep the higher-priority newest searches at their usual five looks an hour if possible.
    normal = 5 * PAGES * hours
    if regional:
        return free >= normal + 2
    if free >= normal:
        return True
    if free >= 2 * PAGES * hours:
        return now.minute in (5, 35)
    return free >= PAGES and now.minute == 5


def short(db: DB, s: Settings) -> str:
    """Explain why an extra manual sweep could crowd out a scheduled one."""
    calls, again = left(s)
    if calls < 0:
        return ""
    cost, count, _ = forecast(db, s, dt.datetime.now(dt.timezone.utc), again)
    if count is None:
        return "Not started: too many scheduled sweeps are due before eBay's count starts again."
    need = cost * (count + 1) + SPARE
    if calls >= need:
        return ""
    reset = f" Its count starts again at {again[11:16]} UTC." if len(again) >= 16 else ""
    return (
        f"Not started: eBay allows {calls:,} more calls today. The extra sweep, {count} scheduled "
        f"sweeps and a safety margin need about {need:,}.{reset}"
    )
