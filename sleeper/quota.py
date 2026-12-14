"""How many eBay calls are left today. eBay allows the app a fixed number a day; once they are
gone every search is refused until its count starts again, so the page says so before a full
sweep is started by hand and ``/metrics`` carries the number for an alert."""

import time

from . import match
from .config import Settings
from .db import DB
from .ebay_api import BrowseAPI

MINUTES = 10  # eBay is asked this often at most; /metrics is read far more often


class _Seen:  # pylint: disable=too-few-public-methods
    at = 0.0
    got: tuple[int, str] = (-1, "")  # -1: eBay has not said


def left(s: Settings) -> tuple[int, str] | None:
    """(calls left, when the count starts again); None with no keyset or no answer."""
    if not s.ebay_api:
        return None
    if time.monotonic() - _Seen.at > MINUTES * 60 or not _Seen.at:
        _Seen.got = BrowseAPI(s.ebay_client_id, s.ebay_client_secret, tries=1).left() or (-1, "")
        _Seen.at = time.monotonic()
    return None if _Seen.got[0] < 0 else _Seen.got


def short(db: DB, s: Settings) -> str:
    """Why a full sweep should not start now, or "" when it may (also when eBay would not say)."""
    got = left(s)
    need = sum(len(match.searches(w)) for w in db.watched())
    if got is None or got[0] >= need:
        return ""
    return (
        f"Not started: eBay allows {got[0]:,} more calls today and a full sweep makes at least "
        f"{need:,}. Its count starts again at {got[1][11:16]} UTC."
    )
