"""The sweep's alerts on the phone app too, through Apple's push service.

Off unless the APNS_* settings are set. A push runs after the alert channels have answered, and
whatever it does (no phone, refused, raised) is a log line: the run record counts the channels
only, so a phone never turns a sent alert into a failed one.
"""

from __future__ import annotations

import logging

from fieldkit import push

from .config import Settings
from .db import DB

log = logging.getLogger(__name__)


def send(
    db: DB,
    s: Settings,
    title: str,
    body: str,
    *,
    open: str | None = None,  # pylint: disable=redefined-builtin  # fieldkit's name
    collapse: str | None = None,
) -> None:
    try:
        push.send(db, s.common, title, body, open=open, collapse=collapse)
    except Exception as e:
        log.warning("Push not sent: %s", type(e).__name__)
