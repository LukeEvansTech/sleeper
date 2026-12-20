"""A favourite is a listing. A Gixen observation is never an approval or a reservation."""

from __future__ import annotations

import datetime as dt
import time

from fastapi import FastAPI, HTTPException
from fieldkit import scheduler
from fieldkit.db import fingerprint

from . import gixen, pictures, snipes
from .config import Settings
from .db import DB

MY_SNIPES = "https://www.gixen.com/main/"
LABELS = {
    "review": "Needs approval",
    "checking": "Checking Gixen",
    "sending": "Sending bid",
    "uncertain": "Check Gixen",
    "scheduled": "Snipe set",
    "won": "Won",
    "lost": "Lost",
    "outbid": "Outbid",
    "check": "Check Gixen",
}


def connected(s: Settings) -> bool:
    return bool(s.snipes.polling and s.snipes.username and s.snipes.password)


def snapshot(db: DB, s: Settings) -> dict:
    if connected(s):
        last = db.get("my_snipes", {})
        if last.get("account") == fingerprint(s.snipes.username):
            return last
    return {}


def poll(db: DB, s: Settings) -> None:
    """Keep the last good read across failures. Back off for an hour after a failed login."""
    last = snapshot(db, s)
    now = int(time.time())
    if not connected(s) or now < last.get("retry", 0):
        return
    if db.one("SELECT 1 FROM snipes WHERE state IN ('checking','sending')"):
        return
    rows = gixen.poll(s.snipes)
    if rows is None:
        delay = min(last.get("delay", 1800) * 2, 86400)
        last.update(failed=True, retry=now + delay, delay=delay)
    else:
        last = {"items": rows, "checked": now, "retry": now + 600}
    db.put("my_snipes", last | {"account": fingerprint(s.snipes.username)})


def start(db: DB, s: Settings) -> None:
    if connected(s):
        # Check on the next minute after startup. The persisted deadline limits actual logins.
        scheduler.start("* * * * *", s.common.timezone, lambda: poll(db, s), name="Gixen")


def _stamp(seconds: int) -> str | None:
    return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).isoformat() if seconds else None


def _end(iso: str | None) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(iso).astimezone() if iso else None
    except (ValueError, OverflowError, OSError):
        return None


class Index:
    """Read once per phone request, independent of the first 400 deals and the active filter."""

    def __init__(self, db: DB, s: Settings):
        self.saved = {(r["item_id"], r["kind"]) for r in db.all("SELECT * FROM favourites")}
        last = snapshot(db, s)
        checked = last.get("checked", 0)
        self.stale = bool(last.get("failed") or (checked and time.time() - checked > 1200))
        self.checked = _stamp(checked)
        remote = last.get("items", {})
        self.bids: dict[str, dict] = {}
        with db.tx() as c:
            c.execute("BEGIN")
            self.reserved = snipes.reserved(c)[0] / 100
            rows = c.execute(
                """SELECT s.*, l.ends AS listing_end, l.active FROM snipes s
                   LEFT JOIN listings l ON l.item_id=s.item_id AND l.kind='psa'
                   WHERE state IN (?,?,?,?) OR (? AND state='review')""",
                (*snipes.RESERVED, s.sniping),
            )
            for row in rows:
                q = dict(row)
                item, state = q["item_id"], q["state"]
                end = _end(snipes.auction_end(q))
                if state == "review" and (
                    item in remote
                    or not q["active"]
                    or not end
                    or end <= dt.datetime.now().astimezone() + snipes.BUFFER
                ):
                    continue
                if state == "scheduled" and checked > q["updated"]:
                    # A cancellation, a missing row or a different result never unlocks a bid.
                    state = remote.get(item, "check")
                self.bids[item] = {
                    "title": q["title"],
                    "state": state,
                    "bid": q["bid"] / 100,
                    "delivered": (q["bid"] + q["delivery"]) / 100,
                    "ends": end.isoformat() if end else None,
                    "url": s.common.link(f"/snipes/{item}") if s.snipe_origin else MY_SNIPES,
                }
        for item, state in remote.items():
            self.bids.setdefault(item, {"state": state, "url": MY_SNIPES})
        for item, bid in self.bids.items():
            bid["item_id"] = item
            state = bid.pop("state")
            if self.stale and state == "scheduled":
                state = "check"
            bid["status"] = {"state": state, "label": LABELS[state], "url": bid.pop("url")}

    def mark(self, listing: dict) -> dict:
        item, kind = listing["item_id"], listing["kind"]
        listing["saved"] = (item, kind) in self.saved
        if bid := self.bids.get(item):
            listing["snipe"] = bid["status"]
            listing["gixen_url"] = bid["status"]["url"]
        return listing

    def page(self, s: Settings, rows: list[dict]) -> dict:
        favourites = []
        for row in rows:
            if bid := self.bids.get(row["item_id"]):
                if "kind" not in bid or row["kind"] == "psa":
                    bid["kind"] = row["kind"]
                    bid["image"] = pictures.url(row)
                    bid.setdefault("title", row["title"])
                    if "ends" not in bid and (end := _end(row["ends"])):
                        bid["ends"] = end.isoformat()
            if (row["item_id"], row["kind"]) in self.saved:
                favourites.append(row)
        for bid in self.bids.values():
            bid.setdefault("title", f"eBay item {bid['item_id']}")
        return {
            "connected": connected(s),
            "approvals": s.sniping,
            "checked": self.checked,
            "stale": self.stale,
            "reserved": self.reserved,
            "budget": s.snipes.budget if s.sniping else None,
            "snipes": sorted(self.bids.values(), key=lambda b: b.get("ends") or "z"),
            "favourites": favourites,
        }


def add_routes(app: FastAPI, db: DB) -> None:
    @app.put("/api/v1/watchlist/{item}/{kind}")
    def save(item: str, kind: str) -> dict:
        with db.tx() as c:
            c.execute("BEGIN IMMEDIATE")
            if not c.execute(
                "SELECT 1 FROM listings WHERE item_id=? AND kind=?", (item, kind)
            ).fetchone():
                raise HTTPException(404, "Listing not found.")
            c.execute("INSERT OR IGNORE INTO favourites VALUES (?, ?)", (item, kind))
        return {"saved": True}

    @app.delete("/api/v1/watchlist/{item}/{kind}")
    def remove(item: str, kind: str) -> dict:
        db.run("DELETE FROM favourites WHERE item_id=? AND kind=?", item, kind)
        return {"saved": False}
