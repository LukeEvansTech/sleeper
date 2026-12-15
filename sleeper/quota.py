"""How many eBay calls are left today. eBay allows the app a fixed number a day; once they are
gone every search is refused until its count starts again, so the page says so before a full
sweep is started by hand and ``/metrics`` carries the number for an alert."""

import time

from . import match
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


def short(db: DB, s: Settings, spare: int = 0) -> str:
    """Why a full sweep should not start now, or "" when it may (also when eBay would not say).
    ``spare`` asks for that many calls more."""
    calls, again = left(s)
    # prints of one card share a search, and a sweep makes it once
    need = len({match.search_url(q) for w in db.watched() for _, q in match.searches(w)})
    if calls < 0 or calls >= need + spare:
        return ""
    return (
        f"Not started: eBay allows {calls:,} more calls today and a full sweep makes at least "
        f"{need:,}. Its count starts again at {again[11:16]} UTC."
    )
