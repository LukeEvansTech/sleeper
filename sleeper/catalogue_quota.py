"""Persistent token buckets for metered catalogue and report requests."""

from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from time import time

from fieldkit import net

from .db import DB


@dataclass(frozen=True)
class Plan:
    name: str
    burst: int
    interval: int
    limits: str


# Even starting full, a window of W seconds admits at most burst + floor(W / interval).
# Reserve room for the burst when choosing the refill rate, including a 31-day month.
PLANS = {
    "justtcg": Plan("JustTCG", 8, 45 * 60, "10/minute · 100/day · 1,000/month"),
    "pokeinvest": Plan("PokeInvest", 4, 45 * 60, "50/day without a key"),
    "regional": Plan("eBay comparison", 2, 4 * 3600, "Two Browse calls per comparison"),
    "pokewallet": Plan("PokeWallet", 16, 88, "100/hour · 1,000/day"),
}
HOUR = 3600
DAY = HOUR * 24


@dataclass(frozen=True)
class Status:
    plan: Plan
    ready: int
    retry_at: float
    remaining: dict[str, int]

    @property
    def message(self) -> str:
        if self.ready:
            return ""
        when = datetime.fromtimestamp(math.ceil(self.retry_at), timezone.utc)
        return f"{self.plan.name} is unavailable for new requests. Try again at {when:%H:%M:%S UTC on %d %b}."


class Limited(ValueError):
    def __init__(self, status: Status):
        super().__init__(status.message)
        self.headers = {"Retry-After": str(max(1, math.ceil(status.retry_at - time())))}


def _read(c: sqlite3.Connection, service: str, now: float) -> dict:
    row = c.execute("SELECT value FROM kv WHERE key=?", (service + ".quota",)).fetchone()
    if row:
        state = json.loads(row["value"])
    else:
        # Preserve a refusal recorded by the previous release.
        old = c.execute("SELECT value FROM kv WHERE key=?", (service + ".pause",)).fetchone()
        state = {"full": 0, "pause": json.loads(old["value"]) if old else 0, "calls": 0, "left": {}}
    state["left"] = {k: v for k, v in state["left"].items() if v[1] > now}
    return state


def _write(c: sqlite3.Connection, service: str, state: dict) -> None:
    c.execute(
        "INSERT OR REPLACE INTO kv (key,value) VALUES (?,?)",
        (service + ".quota", json.dumps(state)),
    )


def _status(service: str, state: dict, now: float) -> Status:
    plan = PLANS[service]
    # Store the time the bucket will be full. Idle time never builds extra credit.
    used = math.ceil(max(0, state["full"] - now) / plan.interval)
    ready = plan.burst - used
    retry = max(state["pause"], state["full"] - (plan.burst - 1) * plan.interval)
    for left, reset in state["left"].values():
        ready = min(ready, left)
        if not left:
            retry = max(retry, reset)
    return Status(
        plan,
        0 if retry > now else max(0, ready),
        retry,
        {k: v[0] for k, v in state["left"].items()},
    )


def status(db: DB, service: str) -> Status:
    with db.tx() as c:
        now = time()
        return _status(service, _read(c, service, now), now)


def reserve(db: DB, service: str) -> int:
    """Charge even failed attempts. Release SQLite before making the HTTP request."""
    with db.tx() as c:
        c.execute("BEGIN IMMEDIATE")
        now = time()
        state = _read(c, service, now)
        current = _status(service, state, now)
        if not current.ready:
            raise Limited(current)
        state["full"] = max(now, state["full"]) + current.plan.interval
        state["calls"] += 1
        for counter in state["left"].values():
            counter[0] -= 1
        _write(c, service, state)
        return state["calls"]


def _remaining(service: str, response: net.Response) -> dict[str, int]:
    """Provider figures also include usage outside Sleeper, such as earlier syncs."""
    left = {}
    if service == "pokewallet":
        for period in ("hour", "day"):
            value = response.headers.get("x-ratelimit-remaining-" + period, "")
            if value.isdecimal() and len(value) <= 10:
                # The first response of an hour can still report the full allowance.
                left[period] = max(0, int(value) - 1)
    elif service == "justtcg":
        try:
            meta = response.json().get("_metadata") or {}
        except (ValueError, AttributeError):
            return left
        if isinstance(meta, dict):
            for period, key in (
                ("day", "apiDailyRequestsRemaining"),
                ("month", "apiRequestsRemaining"),
            ):
                if isinstance(meta.get(key), int) and not isinstance(meta[key], bool):
                    left[period] = max(0, meta[key])
    return left


def _pause(header: str, now: float) -> float:
    if header.isdecimal() and len(header) <= 10:
        return now + int(header)
    try:
        return parsedate_to_datetime(header).timestamp()
    except (ValueError, TypeError, OverflowError, OSError):
        return 0


def record(db: DB, service: str, call: int, response: net.Response) -> Status:
    remaining = _remaining(service, response)
    with db.tx() as c:
        c.execute("BEGIN IMMEDIATE")
        now = time()
        state = _read(c, service, now)
        if response.status in (401, 403, 429, 503):
            requested = _pause(response.headers.get("retry-after", ""), now)
            minimum = now if response.status == 503 else now + HOUR
            state["pause"] = max(state["pause"], minimum, requested)
        for period, count in remaining.items():
            # The monthly anniversary isn't returned. Recheck on demand after midnight
            # UTC. The local 31-day bound applies continuously across every reset.
            window = HOUR if period == "hour" else DAY
            reset = (now // window + 1) * window
            left = max(0, count - (state["calls"] - call))
            if period in state["left"]:
                left = min(left, state["left"][period][0])
            state["left"][period] = [left, reset]
        _write(c, service, state)
        return _status(service, state, now)
