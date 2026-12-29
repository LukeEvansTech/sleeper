"""A favourite is a listing. A Gixen observation is never an approval or a reservation."""

from __future__ import annotations

import datetime as dt
import json
import math
import sqlite3
import time
from html import escape
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException
from fieldkit import delivery, mail, notify, people, reminders, runs, scheduler
from fieldkit.db import fingerprint

from . import gixen, pictures, snipes
from .config import Settings
from .db import DB

MY_SNIPES = "https://www.gixen.com/main/"
RESULTS = {"won", "lost"}
POLL_INTERVAL = 60 * 60
WEEK = 7 * 86400
LABELS = {
    "review": "Needs approval",
    "checking": "Checking Gixen",
    "sending": "Sending bid",
    "uncertain": "Check Gixen",
    "scheduled": "Snipe set",
    "awaiting": "Awaiting result",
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
    # Older snapshots scheduled a retry just ten minutes after a successful read.
    if "checked" in last and now - last["checked"] < POLL_INTERVAL:
        return
    if db.one("SELECT 1 FROM snipes WHERE state IN ('checking','sending')"):
        return
    account = fingerprint(s.snipes.username)
    current = gixen.poll(s.snipes)
    if current is None:
        delay = min(last.get("delay", 1800) * 2, 86400)
        last.update(failed=True, retry=now + delay, delay=delay)
    else:
        rows = current.items.copy()
        # A missing link cannot settle a mirrored auction. Keep this guard per item
        # so later single-server bids still get results after a subscription change.
        key = f"gixen_mirror:{account}"
        mirrored = db.get(key, {})
        for item, state in rows.items():
            if current.mirror or item in mirrored:
                mirrored[item] = now
                if not current.mirror and state == "lost":
                    rows[item] = "check"
        db.put(key, {item: seen for item, seen in mirrored.items() if seen >= now - WEEK})
        # Pre-upgrade snapshots called some ended auctions "check" or "outbid".
        # On upgrade only a previously scheduled bid is known to have been live.
        previous = last.get("items", {})
        with db.tx() as c:
            c.execute("BEGIN IMMEDIATE")
            for item, result in rows.items():
                if result in RESULTS:
                    due = last.get("results") or previous.get(item) == "scheduled"
                    c.execute(
                        """INSERT INTO snipe_results (account,item_id,result,observed,changed,alert)
                           VALUES (?,?,?,?,?,?) ON CONFLICT(account,item_id)
                           DO UPDATE SET result=excluded.result,changed=excluded.changed,
                               alert=CASE WHEN excluded.alert='baseline' THEN 'baseline'
                                          ELSE 'correction' END
                           WHERE result!=excluded.result""",
                        (account, item, result, now, now, "pending" if due else "baseline"),
                    )
            _release_losses(c, account, rows, now)
        last = {"items": rows, "checked": now, "retry": now + POLL_INTERVAL, "results": True}
    db.put("my_snipes", last | {"account": account})
    _tell_results(db, s, account)


def _release_after(q: dict, changed: int) -> int | None:
    """A correction to lost starts a fresh week. An old result cannot settle a new bid."""
    end = snipes.final_minute_end(q)
    if end is None or changed <= q["updated"]:
        return None
    return max(changed + WEEK, end)


def _release_losses(c: sqlite3.Connection, account: str, rows: dict, now: int) -> None:
    """Run after corrections in a successful poll, under the same write lock."""
    candidates = c.execute(
        """SELECT s.item_id,s.ends,s.updated,l.ends AS listing_end,r.changed
           FROM snipes s JOIN snipe_results r ON r.item_id=s.item_id AND r.account=s.gixen_account
           LEFT JOIN listings l ON l.item_id=s.item_id AND l.kind=COALESCE(s.manual_kind,'psa')
           WHERE s.state IN ('scheduled','uncertain') AND r.account=?
             AND r.result='lost' AND r.changed<=?""",
        (account, now - WEEK),
    ).fetchall()
    for q in candidates:
        # Gixen can remove a settled row before the week is up. An explicit
        # conflicting status still blocks release, including an unreadable mirror.
        item = q["item_id"]
        if rows.get(item) not in (None, "lost"):
            continue
        due = _release_after(dict(q), q["changed"])
        if due is not None and now >= due:
            c.execute("UPDATE snipes SET state='closed',updated=? WHERE item_id=?", (now, item))


def _tell_results(db: DB, s: Settings, account: str) -> None:
    """Retry refusals for a week. Keep the ledger so a returning item cannot alert again."""
    db.run(
        """UPDATE snipe_results SET alert='expired'
           WHERE account=? AND alert IN ('pending','correction') AND changed<?""",
        account,
        int(time.time()) - WEEK,
    )
    if not snipes.has_recipient(db, s):
        return
    for row in db.all(
        """SELECT item_id,result,changed,alert FROM snipe_results
           WHERE account=? AND alert IN ('pending','correction')""",
        account,
    ):
        item, result = row["item_id"], row["result"]
        listing = db.one(
            """SELECT title,kind FROM listings JOIN wants ON wants.id=listings.want_id
               WHERE item_id=? ORDER BY kind='psa' DESC LIMIT 1""",
            item,
        )
        path = f"{item}/{listing['kind']}" if listing else ""
        title = listing["title"] if listing else f"eBay item {item}"
        # FieldKit keeps separate receipts. Retry a refusal without repeating a
        # successful push, even if the process stopped before the database update.
        prefix = "Updated result · " if row["alert"] == "correction" else ""
        receipt = delivery.deliver(
            db,
            s.common,
            f"snipe-result/{account}/{item}/{result}/{row['changed']}",
            f"{prefix}You {result} the auction",
            title,
            s.common.link(f"/deal/{path}") if path else "",
            "Open listing",
            open=f"deals/{path}" if path else None,
            collapse=f"snipe/{item}",
        )
        paths = {*receipt.channels, receipt.phone} - {"off"}
        # The last phone may have expired between the check and delivery.
        if not paths and not receipt.channels:
            continue
        # An aggregate unknown can also mean the delivery lock was busy.
        # Receipts prevent replaying any path with an ambiguous send.
        if paths & {"failed", "unknown"}:
            continue
        status = "sent" if paths else "off"
        db.run(
            """UPDATE snipe_results SET alert=? WHERE account=? AND item_id=?
               AND result=? AND changed=? AND alert=?""",
            status,
            account,
            item,
            result,
            row["changed"],
            row["alert"],
        )


WINDOWS = {
    86400: reminders.Window("day", "24 hours before"),
    21600: reminders.Window("six_hours", "6 hours before", False),
    3600: reminders.Window("hour", "1 hour before"),
    1800: reminders.Window("half_hour", "30 minutes before", False),
    900: reminders.Window("final", "15 minutes before"),
    300: reminders.Window("five_minutes", "5 minutes before", False),
}


def remind(db: DB, s: Settings) -> None:
    """Read the saved auctions independently of shop sweeps and Gixen credentials."""
    if not reminders.enabled(db):
        return
    with runs.only(db, name="reminders") as mine:
        if not mine:
            return
        windows = reminders.selected(db, WINDOWS)
        if not windows:
            return
        remote = snapshot(db, s).get("items", {})
        for row in db.all("""SELECT l.item_id, l.kind, l.title, l.ends FROM favourites f
               JOIN listings l USING(item_id, kind)
               WHERE l.active AND l.auction AND l.ends IS NOT NULL
               ORDER BY l.ends, l.kind='psa' DESC"""):
            item = row["item_id"]
            if remote.get(item) in ("scheduled", "won", "lost"):
                continue
            if db.one(
                """SELECT 1 FROM snipes WHERE item_id=?
                   AND state IN ('checking','sending','uncertain','scheduled')""",
                item,
            ):
                continue
            end = _end(row["ends"])
            if not end or not reminders.enabled(db):
                continue
            left = end.timestamp() - time.time()
            window = reminders.stage(left, windows)
            if window and left > 0:
                _alert(db, s, dict(row), end, window, left)


def _alert(db: DB, s: Settings, row: dict, end: dt.datetime, window: str, left: float) -> None:
    c = s.common
    item = row["item_id"]
    event = f"auction-reminder/{item}/{int(end.timestamp())}/{window}"
    path = f"{item}/{row['kind']}"
    link = c.link(f"/deal/{path}")
    minutes = math.ceil(left / 60)
    title = f"Auction ends in {minutes} min" if minutes < 60 else "Auction ending soon"
    local = end.astimezone(ZoneInfo(c.timezone))
    body = f"{row['title']} · Ends {local:%a %d %b at %H:%M %Z}"
    if snipes.has_recipient(db, s):
        delivery.deliver(
            db,
            c,
            event,
            title,
            body,
            link,
            "Open listing",
            open=f"deals/{path}",
            collapse=f"auction/{item}",
        )
    c = people.addressed(db, c)
    if not c.mail_on or db.get(event, "") in ("sent", "unknown"):
        return
    # A crash during SMTP leaves acceptance uncertain. Only retry a definite refusal.
    db.put(event, "unknown")
    result = mail.send(
        c.smtp_host,
        c.smtp_port,
        c.mail_from,
        c.mail_to,
        f"Sleeper · {title}",
        f'<p>{escape(body)}</p><p><a href="{escape(link)}">Open listing</a></p>',
        f"{body}\n{link}",
        from_name="Sleeper",
    )
    if result == "sent" or mail.outcome(result) == mail.Outcome.REJECTED:
        db.put(event, result)
    notify.keep(db, title, body, result, link=link, common=c)


def start(db: DB, s: Settings) -> None:
    scheduler.start("* * * * *", s.common.timezone, lambda: remind(db, s), name="Reminders")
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


def status(bid: dict, ends: str | None = None) -> dict:
    """eBay end times are stored to the minute. Only Gixen can settle a bid."""
    current = bid["status"]
    if current["state"] == "scheduled" and (end := _end(bid.get("ends") or ends)):
        if time.time() >= end.timestamp() + 60:
            return current | {"state": "awaiting", "label": LABELS["awaiting"]}
    return current


class Index:
    """Combine local reservations and Gixen observations for the phone and the site."""

    def __init__(self, db: DB, s: Settings):
        self.saved = {(r["item_id"], r["kind"]) for r in db.all("SELECT * FROM favourites")}
        last = snapshot(db, s)
        checked = last.get("checked", 0)
        self.stale = bool(
            last.get("failed") or (checked and time.time() - checked > 2 * POLL_INTERVAL)
        )
        self.checked = _stamp(checked)
        remote = last.get("items", {})
        losses = {}
        if last:
            # Keep a result for a week after confirmation and while money is still reserved.
            for result in db.all(
                """SELECT item_id,result,changed FROM snipe_results WHERE account=? AND
                   (observed>=? OR item_id IN (SELECT item_id FROM snipes
                                                WHERE state IN ('scheduled','uncertain')))""",
                last["account"],
                int(time.time()) - WEEK,
            ):
                item = result["item_id"]
                if result["result"] == "lost":
                    losses[item] = result["changed"]
                if remote.get(item) in (None, "check", "outbid"):
                    remote[item] = result["result"]
        self.bids: dict[str, dict] = {}
        self.manual_kinds: dict[str, str] = {}
        with db.tx() as c:
            c.execute("BEGIN")
            self.reserved = snipes.reserved(c)[0] / 100
            rows = c.execute(
                """SELECT s.*, l.ends AS listing_end, l.active, l.usd, l.bids FROM snipes s
                   LEFT JOIN listings l ON l.item_id=s.item_id AND l.kind=COALESCE(s.manual_kind,'psa')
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
                if (
                    state in ("scheduled", "uncertain")
                    and q["gixen_account"]
                    and last
                    and q["gixen_account"] != last["account"]
                ):
                    state = "check"
                elif checked > q["updated"]:
                    if state == "scheduled" or (
                        state == "uncertain" and remote.get(item) in RESULTS
                    ):
                        state = remote.get(item, "check")
                if q["manual_kind"]:
                    self.manual_kinds[item] = q["manual_kind"]
                self.bids[item] = {
                    "title": q["title"],
                    "state": state,
                    "bid": q["bid"] / 100,
                    "delivered": (q["bid"] + q["delivery"]) / 100,
                    "next_bid": snipes.passed(q) / 100 or None,
                    "ends": end.isoformat() if end else None,
                    "url": s.common.link(f"/snipes/{item}") if s.snipe_origin else MY_SNIPES,
                }
                if state == "lost" and item in losses and q["gixen_account"]:
                    if due := _release_after(q, losses[item]):
                        self.bids[item]["release_after"] = _stamp(due)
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
            listing["snipe"] = status(bid, listing.get("ends"))
            listing["gixen_url"] = bid["status"]["url"]
        return listing

    def page(self, db: DB, s: Settings) -> dict:
        """Include Gixen-only items, even after the auction leaves the live listings."""
        rows = db.all(
            """SELECT l.*, CASE WHEN l.auction AND o.status='sold' AND o.bids>0
                                    AND o.currency='USD' THEN o.final_usd END AS final
               FROM (SELECT l.* FROM listings l JOIN favourites f USING (item_id,kind)
                     UNION SELECT * FROM listings WHERE item_id IN (SELECT value FROM json_each(?))) l
               LEFT JOIN outcomes o USING (item_id)
               ORDER BY l.ends, l.item_id, l.kind""",
            json.dumps(list(self.bids)),
        )
        favourites = []
        for listing in rows:
            row = dict(listing)
            price = row.pop("final")
            if bid := self.bids.get(row["item_id"]):
                if "kind" not in bid or row["kind"] == self.manual_kinds.get(row["item_id"], "psa"):
                    bid["kind"] = row["kind"]
                    bid["image"] = pictures.url(row)
                    bid["image_full"] = pictures.preview(row)
                    if bid["status"]["state"] in RESULTS and price:
                        bid["final"] = price
                    bid.setdefault("title", row["title"])
                    if "ends" not in bid and (end := _end(row["ends"])):
                        bid["ends"] = end.isoformat()
            if (row["item_id"], row["kind"]) in self.saved:
                favourites.append(row)
        for bid in self.bids.values():
            bid.setdefault("title", f"eBay item {bid['item_id']}")
            bid["status"] = status(bid)
        return {
            "connected": connected(s),
            "approvals": s.sniping,
            "checked": self.checked,
            "stale": self.stale,
            "reserved": self.reserved,
            "budget": None,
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
