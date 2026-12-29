"""Every bid is a separate decision. Only the approval POST can spend a ticket."""

from __future__ import annotations

import datetime as dt
import json
import math
import re
import secrets
import sqlite3
import time
from decimal import Decimal
from typing import NamedTuple
from zoneinfo import ZoneInfo

from fieldkit import delivery, push
from fieldkit.db import fingerprint

from . import checklists, ebay_api, gixen, match, photos, slab, snipe_market, value
from .config import Settings
from .db import DB

RESERVED = ("checking", "sending", "uncertain", "scheduled")
LABELS = {
    "review": "Needs approval",
    "checking": "Checking Gixen",
    "sending": "Confirming with Gixen",
    "skipped": "Skipped",
    "expired": "No longer eligible",
    "stopped": "Stopped before submission",
    "scheduled": "Scheduled on Gixen",
    "uncertain": "Check My Snipes before bidding again",
    "closed": "Reservation released",
}
BUFFER = dt.timedelta(minutes=5)


def next_bid(r: dict) -> int:
    """The least this listing accepts now, in cents."""
    return value.minimum_bid(r["usd"], int((r["bids"] or "0").split()[0]))


def passed(q: dict) -> int:
    """The next bid of a proposal whose suggestion is now too low to place, else 0. Needs the
    listing's price, bids and active beside the snipe."""
    if q["state"] != "review" or not q["active"]:
        return 0
    cents = next_bid(q)
    return cents if q["bid"] < cents else 0


def quote(r: dict, w: dict, market: dict) -> dict | None:
    """A candidate before the photo check. The market limit includes delivery."""
    if (
        not r["active"]
        or not r["auction"]
        or r["kind"] != "psa"
        or r["star"].startswith("g")
        or r["changed_photo"]
    ):
        return None
    if (
        not w["_enabled"]
        or w.get("_owned")
        or r["cur"] != "USD"
        or not re.fullmatch(r"[0-9]{9,15}", r["item_id"])
    ):
        return None
    if (
        not r["img"]
        or not r["gallery"]
        or not re.fullmatch(r"[0-9]+ bids?", r["bids"])
        or not match.keep(w, "psa", r["title"], r["title"])
        or match.bucket(w, "psa", r["title"]) != r["star"]
    ):
        return None
    ship = r["ship"]
    left = value.hours_left(r)
    if not market["limit"]:
        return None
    if (
        ship is None
        or not math.isfinite(ship)
        or ship < 0
        or not math.isfinite(r["usd"])
        or r["usd"] <= 0
    ):
        return None
    if left is None or left * 3600 <= BUFFER.total_seconds():
        return None
    limit = market["limit"] / 100 - ship
    # Past the limit this stays below the next bid. It must not follow the price, or every rise
    # would replace the ticket. `candidates` decides which of those auctions to keep.
    bid = value.review_bid(limit, r["usd"], int(r["bids"].split()[0])) or value.snipe_bid(limit)
    if bid is None:
        return None
    return {
        "item_id": r["item_id"],
        "want_id": w["_id"],
        "title": r["title"],
        "bid": round(bid * 100),
        "delivery": round(ship * 100),
        "median": market["median_90"],
        "sales": market["sales_90"],
        "ends": r["ends"],
    }


def has_recipient(db: DB, s: Settings) -> bool:
    """Push-only installations need a phone still eligible for decisions and results."""
    if any(url.strip() for url in s.common.apprise_urls.split(",")):
        return True
    if not s.common.push_on:
        return False
    # Match FieldKit's send cutoff without expiring registrations on a read.
    days = s.common.apns_keep_days
    phones = push.phones(db)
    if days <= 0:
        return bool(phones)
    before = time.time() - days * 86400
    for phone in phones:
        seen = phone["last_seen"]
        if not isinstance(seen, (int, float)) or seen >= before:
            return True
    return False


def tracking(db: DB, s: Settings) -> bool:
    """Keep checking reservations and undelivered results after new bids are disabled."""
    return s.sniping or bool(
        db.one(
            "SELECT 1 FROM snipes WHERE state IN (?,?,?,?) OR (state='stopped' AND notified=0) LIMIT 1",
            *RESERVED,
        )
    )


def candidates(db: DB, s: Settings, run_id: int, *, checked: bool) -> dict[str, dict]:
    if not s.sniping or not has_recipient(db, s):
        return {}
    rows = db.all(
        """SELECT l.* FROM listings l
                   WHERE l.last_run = ? AND l.active AND l.auction AND l.kind = 'psa'
                   AND NOT EXISTS (SELECT 1 FROM blocked WHERE item_id=l.item_id)
                   AND NOT EXISTS (SELECT 1 FROM owned WHERE want_id=l.want_id)
                   AND NOT EXISTS (SELECT 1 FROM snipes WHERE item_id=l.item_id
                                   AND state NOT IN ('review','expired')
                                   AND NOT (state='stopped' AND notified=1))
                   ORDER BY l.ends, l.item_id""",
        run_id,
    )
    if not rows:
        return {}
    with db.tx() as c:
        owned = owned_prints(c)
        offered = {x[0] for x in c.execute("SELECT item_id FROM snipes")}
    wants = {w["_id"]: w for w in db.wants(enabled_only=True)}
    defaults = db.defaults()
    result = {}
    markets: dict = {}
    with db.tx() as c:
        c.execute("BEGIN")
        for row in rows:
            r = dict(row)
            w = wants.get(r["want_id"])
            if not w or overlaps(printing(w), owned) or r["star"].startswith("g"):
                continue
            key = (r["want_id"], r["star"])
            if key not in markets:
                markets[key] = snipe_market.read(c, s, w, r["star"], defaults)
            market = markets[key]
            q = proposal(s, r, w, market) if checked else quote(r, w, market)
            if not q:
                continue
            # An auction offered before stays after its price passes the limit. A new one is not offered.
            q["over"] = q["bid"] < next_bid(r)
            if not q["over"] or r["item_id"] in offered:
                result[r["item_id"]] = q
    return result


def printing(w: dict) -> str:
    """Keep both identifiers in the reservation, even if the want is later edited or removed."""
    name = checklists.NUMBER.sub(" ", w["who"])
    fallback = (str(w.get("set") or "").strip().casefold(), " ".join(name.casefold().split()))
    return json.dumps([w.get("lang") or "english", checklists.key(w), fallback])


def owned_prints(c: sqlite3.Connection) -> set[str]:
    rows = c.execute("SELECT w.spec FROM wants w JOIN owned o ON o.want_id=w.id")
    return {printing(json.loads(r[0])) for r in rows}


def overlaps(candidate: str, held: set[str]) -> bool:
    """Prefer collector numbers. When one is absent, or only one want names its set code, compare
    names within the set and language."""
    lang, key, name = json.loads(candidate)
    for other in held:
        other_lang, other_key, other_name = json.loads(other)
        if lang != other_lang:
            continue
        if key and key == other_key:
            return True
        if key and other_key and key[1] != other_key[1]:
            continue
        # "Cloud FIN #551" and "Cloud" are one card: the set code is no part of its name. Two codes
        # that share a name and number would also match, and a refused bid is the safe mistake.
        codes = {name[0]} | {k[0].casefold() for k in (key, other_key) if k}
        if name[0] == other_name[0] and _bare(name[1], codes) == _bare(other_name[1], codes):
            return True
    return False


def _bare(name: str, codes: set[str]) -> list[str]:
    words = (word.strip("(),") for word in name.split())
    return [word for word in words if word and word not in codes]


def proposal(s: Settings, r: dict, w: dict, market: dict) -> dict | None:
    """A failed or inconclusive label read may allow a deal alert, never a bid."""
    art, read = json.loads(r["art"] or "{}"), json.loads(r["slab"] or "{}")
    if (
        art.get("verdict") != "match"
        or art.get("retry")
        or read.get("grader") != "PSA"
        or read.get("sure") is not True
        or slab.grade_of(read) != 10
    ):
        return None
    if (
        any(read.get(k) for k in ("pending", "hold", "failed"))
        or slab.stale(read, w)
        or slab.unsure(read, w)
        or slab.wrong(read, w, r["star"])
    ):
        return None
    if w.get("lang") not in (None, "", "english") and not read.get("lang"):
        return None
    q = quote(r, w, market)
    if q:
        q["printing"] = printing(w)
        basis = [
            q,
            [market[k] for k in ("days", "median", "sales", "cheapest", "limit")],
            ebay_api.full_size(r["img"]),
            sorted(json.loads(r["gallery"])),
            r["star"],
            art.get("ref"),
            {k: v for k, v in w.items() if not k.startswith("_")},
            s.snipes.username,
        ]
        q["revision"] = fingerprint(json.dumps(basis, sort_keys=True))
    return q


def update(db: DB, s: Settings, run_id: int) -> None:
    """Only a confirmed stop before Add can be proposed again after an approval."""
    choices = candidates(db, s, run_id, checked=True)
    now = int(time.time())
    with db.tx() as c:
        c.execute("BEGIN IMMEDIATE")
        # Add is impossible until 'sending' is committed. Neither state is ever replayed.
        c.execute(
            """UPDATE snipes SET state=CASE state WHEN 'checking' THEN 'stopped' ELSE 'uncertain' END,
                      notified=0,notifying_until=0 WHERE state IN ('checking','sending') AND updated < ?""",
            (now - 300,),
        )
        if not s.sniping:
            return
        c.execute(
            """UPDATE snipes SET state='expired', updated=? WHERE state='review' AND
                  (ends <= ? OR item_id NOT IN (SELECT item_id FROM listings WHERE active AND kind='psa')
                  OR (item_id IN (SELECT item_id FROM listings WHERE last_run=? AND kind='psa')
                  AND item_id NOT IN (SELECT key FROM json_each(?))))""",
            (now, (dt.datetime.now() + BUFFER).isoformat(), run_id, json.dumps(choices)),
        )
        for q in choices.values():
            c.execute(
                """INSERT INTO snipes(item_id,want_id,title,printing,bid,delivery,median,sales,ends,
                      revision,ticket,state,updated,notice)
                      VALUES(:item_id,:want_id,:title,:printing,:bid,:delivery,:median,:sales,:ends,
                      :revision,:ticket,'review',:now,:ticket)
                      ON CONFLICT(item_id) DO UPDATE SET manual_kind=NULL,want_id=:want_id,title=:title,printing=:printing,bid=:bid,
                      delivery=:delivery,median=:median,sales=:sales,ends=:ends,revision=:revision,
                      ticket=:ticket,state='review',updated=:now,notifying_until=0,
                      notified=CASE WHEN :over THEN notified
                        WHEN state!='stopped' AND want_id=:want_id AND printing=:printing AND title=:title
                        AND bid=:bid AND delivery=:delivery AND ends=:ends THEN notified ELSE 0 END,
                      notice=CASE WHEN :over THEN notice
                        WHEN state!='stopped' AND want_id=:want_id AND printing=:printing AND title=:title
                        AND bid=:bid AND delivery=:delivery AND ends=:ends THEN notice ELSE :ticket END
                      WHERE state='expired' OR (state='review' AND revision!=:revision)
                         OR (state='stopped' AND notified=1)""",
                dict(q, ticket=secrets.token_urlsafe(24), now=now),
            )


def alerts(db: DB, s: Settings, run_id: int | None, status: str) -> str:
    extra = tell(db, s, run_id if s.sniping else None)
    if not extra:
        return status
    return ", ".join(sorted(set(extra + ([] if status == "nothing new" else [status]))))


def tell(db: DB, s: Settings, run_id: int | None = None, item: str = "") -> list[str]:
    """Keep a failed notification due without ever repeating the browser action."""
    if not has_recipient(db, s):
        return []
    results = []
    for row in db.all(
        """SELECT s.*, l.usd, l.bids, l.active FROM snipes s
             LEFT JOIN listings l ON l.item_id=s.item_id AND l.kind=COALESCE(s.manual_kind,'psa')
             WHERE s.notified=0 AND
             ((s.state IN ('scheduled','uncertain','stopped') AND (s.item_id=? OR ?=''))
              OR (s.state='review' AND l.active AND l.last_run=?))""",
        item,
        item,
        run_id,
    ):
        # Claim just this ticket and status. Release the database before sending, and let a
        # later sweep recover after a crash. Only a successful send sets notified.
        now = int(time.time())
        until = now + 300
        # A claim still set is a crash in the send. Its open receipt would block a retry for good.
        notice = secrets.token_urlsafe(24) if row["notifying_until"] else row["notice"]
        with db.tx() as c:
            claimed = c.execute(
                """UPDATE snipes SET notifying_until=?,notice=? WHERE ticket=? AND state=?
                      AND notified=0 AND notifying_until<=?""",
                (until, notice, row["ticket"], row["state"], now),
            ).rowcount
        if not claimed:
            continue
        i = row["item_id"]
        ends = dt.datetime.fromisoformat(row["ends"]).astimezone(ZoneInfo(s.common.timezone))
        bid, note = passed(dict(row)), ". No suggested bid: next bid"
        if not bid:
            bid, note = row["bid"], " · bid"
        body = (
            f"{row['title']}{note} ${bid/100:.2f}, "
            f"${(bid+row['delivery'])/100:.2f} with delivery before taxes and fees. "
            f"Ends {ends:%a %d %b %H:%M %Z}."
        )
        receipt = delivery.Result((), "unknown")
        try:
            # FieldKit keeps a receipt for each destination. A retry of the same notice and state
            # asks only those that refused it.
            receipt = delivery.deliver(
                db,
                s.common,
                f"snipe/{i}/{notice}/{row['state']}",
                LABELS[row["state"]] if row["manual_kind"] else f"PSA 10 · {LABELS[row['state']]}",
                body,
                s.common.link(f"/snipes/{i}") if s.snipe_origin else "",
                "Review snipe",
                open=f"deals/{i}/{row['manual_kind'] or 'psa'}",
                collapse=f"snipe/{i}",
            )
        finally:
            # As for notify.send, the phone alone decides only when there is no channel.
            status = receipt.required
            # Only plain refusals keep the receipts. After a send the next alert is another one.
            # FieldKit never repeats an unknown outcome, so that alert goes everywhere again: a
            # repeat is better than an alert lost.
            keep = status == "failed" and receipt.phone != "unknown"
            db.run(
                """UPDATE snipes SET notified=?,notifying_until=0,notice=?
                      WHERE ticket=? AND state=? AND notifying_until=?""",
                int(status == "sent"),
                notice if keep else secrets.token_urlsafe(24),
                row["ticket"],
                row["state"],
                until,
            )
        # health.DELIVERED reads the word before the colon: either is an alert still due.
        results.append(
            {
                "failed": "failed: a snipe alert was refused",
                "unknown": "failed: a snipe alert was not confirmed",
            }.get(status, status)
        )
    return results


def reserved(c: sqlite3.Connection) -> tuple[int, set[int], set[str]]:
    rows = c.execute(
        "SELECT want_id, bid+delivery,printing FROM snipes WHERE state IN (?,?,?,?)", RESERVED
    ).fetchall()
    return sum(r[1] for r in rows), {r[0] for r in rows}, {r[2] for r in rows}


class BidRange(NamedTuple):
    minimum: int
    maximum: int  # the market limit: it sets the suggestion, never what may be approved
    market: dict

    def allows(self, bid: int) -> bool:
        return bid >= self.minimum


def manual_terms(c: sqlite3.Connection, s: Settings, item: str, kind: str) -> tuple[dict, dict]:
    """A user-selected listing, independent of automatic PSA recommendations."""
    row = c.execute(
        """SELECT * FROM feed_listings WHERE item_id=? AND kind=? AND active AND auction
           AND item_id NOT IN (SELECT item_id FROM blocked)
           AND item_id NOT IN (SELECT item_id FROM outcomes WHERE status IN ('sold','unsold'))""",
        (item, kind),
    ).fetchone()
    if not row or not re.fullmatch(r"[0-9]{9,15}", item):
        raise Refused("This auction is no longer available.")
    r = dict(row)
    w = DB.read_want(c, r["want_id"])
    if not w or not w["_enabled"] or w["_owned"] or overlaps(printing(w), owned_prints(c)):
        raise Refused("This card is already held or no longer wanted.")
    if r["cur"] != "USD" or r["ship"] is None or not 0 <= r["ship"] < math.inf:
        raise Refused("Bidding needs a USD auction with a known delivery cost.")
    if (value.hours_left(r) or 0) * 3600 <= BUFFER.total_seconds():
        raise Refused("The auction end is unknown or too close.")
    if (
        not r["img"]
        or not r["gallery"]
        or r["changed_photo"]
        or not re.fullmatch(r"[0-9]+ bids?", r["bids"])
        or not 0 < r["usd"] < math.inf
    ):
        raise Refused("Wait for Sleeper to check this listing again.")
    basis = [
        r[k]
        for k in (
            "item_id",
            "kind",
            "title",
            "usd",
            "ship",
            "bids",
            "ends",
            "img",
            "gallery",
            "star",
            "cap",
        )
    ]
    r.update(
        printing=printing(w),
        delivery=round(r["ship"] * 100),
        revision=fingerprint(json.dumps([basis, w, s.snipes.username], sort_keys=True)),
    )
    return r, w


def accept_draft(c: sqlite3.Connection, s: Settings, item: str, ticket: str, now: int) -> None:
    draft = c.execute(
        "SELECT * FROM bid_drafts WHERE item_id=? AND ticket=? AND expires>?", (item, ticket, now)
    ).fetchone()
    if not draft:
        raise Refused("This proposal changed. Review it again.")
    r, _ = manual_terms(c, s, item, draft["kind"])
    if r["revision"] != draft["revision"]:
        raise Refused("The auction changed. Review it again.")
    # Only a confirmed approval reaches here. Never replace an existing reservation.
    changed = c.execute(
        """INSERT INTO snipes(item_id,want_id,title,printing,bid,delivery,median,sales,ends,
                      revision,ticket,state,updated,manual_kind,notice)
                      VALUES(:item_id,:want_id,:title,:printing,0,:delivery,0,0,:ends,
                      :revision,:ticket,'review',:now,:kind,:ticket)
                      ON CONFLICT(item_id) DO UPDATE SET want_id=:want_id,title=:title,printing=:printing,
                      delivery=:delivery,median=0,sales=0,ends=:ends,revision=:revision,ticket=:ticket,
                      state='review',updated=:now,manual_kind=:kind,notified=0,notifying_until=0,
                      notice=:ticket
                      WHERE state IN ('expired','skipped','stopped')""",
        dict(r, ticket=ticket, now=now),
    )
    if not changed.rowcount:
        raise Refused("Check the existing snipe before bidding again.")
    c.execute("DELETE FROM bid_drafts WHERE item_id=?", (item,))


def current(c: sqlite3.Connection, db: DB, s: Settings, q: dict) -> BidRange | None:
    """Recompute from current data. The approval and submission checks hold a write lock."""
    if kind := q.get("manual_kind"):
        r, _ = manual_terms(c, s, q["item_id"], kind)
        if r["revision"] != q["revision"]:
            return None
        return BidRange(next_bid(r), 0, {})
    w = DB.read_want(c, q["want_id"])
    r = c.execute(
        """SELECT * FROM listings WHERE item_id=? AND kind='psa' AND want_id=?
                  AND item_id NOT IN (SELECT item_id FROM blocked)
                  AND item_id NOT IN (SELECT item_id FROM outcomes WHERE status IN ('sold','unsold'))""",
        (q["item_id"], q["want_id"]),
    ).fetchone()
    if not w or not r or overlaps(q["printing"], owned_prints(c)):
        return None
    wants = {x["_id"]: x for x in db.wants(enabled_only=True)}
    if json.loads(r["art"] or "{}").get("refs") != photos.cache_key(s, w, wants):
        return None
    market = snipe_market.read(c, s, w, r["star"], db.defaults())
    check = proposal(s, dict(r), w, market)
    if not check or check["revision"] != q["revision"]:
        return None
    limit = market["limit"] - check["delivery"]
    return BidRange(next_bid(dict(r)), limit, market)


def live(s: Settings, q: dict, r: dict) -> bool:
    """The last Browse read must independently support this exact USD bid."""
    item = ebay_api.BrowseAPI(s.ebay_client_id, s.ebay_client_secret, tries=1).item(
        q["item_id"], zip_code=match.US_ZIP
    )
    if not item or "AUCTION" not in item.get("buyingOptions", []):
        return False
    row = ebay_api.row(item)
    bids = item.get("bidCount")
    price = item.get("currentBidPrice") or (
        item.get("price") if bids == 0 and "FIXED_PRICE" not in item["buyingOptions"] else None
    )
    option: dict = next(iter(item.get("shippingOptions") or []), {})
    ship = option.get("shippingCost")
    if not row or not price or not ship or not isinstance(bids, int) or bids < 0:
        return False
    if any(
        x.get("currency") != "USD" or x.get("convertedFromCurrency") not in (None, "USD")
        for x in (price, ship)
    ):
        return False
    usd = float(price["value"])
    return bool(
        row["id"] == q["item_id"]
        and row["title"] == q["title"]
        and row.get("ends") == q["ends"]
        and dt.datetime.fromisoformat(q["ends"]) > dt.datetime.now() + BUFFER
        and ebay_api.same_gallery(row["gallery"], r["gallery"])
        and ebay_api.full_size(row["img"]) == ebay_api.full_size(r["img"])
        and float(ship["value"]) == q["delivery"] / 100
        and not any(
            a.get("estimatedAvailabilityStatus") == "OUT_OF_STOCK"
            for a in item.get("estimatedAvailabilities", [])
        )
        and math.isfinite(usd)
        and usd > 0
        and q["bid"] >= value.minimum_bid(usd, bids)
    )


class Refused(ValueError):
    """A conflicting decision, safe to show without any request data."""


def auction_end(q: dict) -> str:
    """Honour a later end seen since approval, even if the listing is no longer active."""
    return max(q["ends"], q.get("listing_end") or "")


def final_minute_end(q: dict) -> int | None:
    """Browse stores local time truncated to minutes. Wait out the later minute at a DST fold."""
    try:
        end = dt.datetime.fromisoformat(auction_end(q)).replace(fold=1)
        return math.ceil(end.timestamp()) + 60
    except (ValueError, OverflowError, OSError):
        return None


def releasable(q: dict) -> bool:
    now = int(time.time())
    if now - q["updated"] < 300:
        return False
    if q["state"] == "scheduled":
        end = final_minute_end(q)
        return end is not None and now >= end
    return q["state"] == "uncertain"


def decide(
    db: DB, s: Settings, item: str, ticket: str, action: str, bid: str | None = None
) -> dict | None:
    """Serialize the reservation, never hold SQLite open during browser or Browse calls."""
    if not s.sniping:
        raise Refused("Snipes are off.")
    if action == "approve" and not has_recipient(db, s):
        raise Refused("Register a phone or configure notifications before approving a bid.")
    now = int(time.time())
    with db.tx() as c:
        c.execute("BEGIN IMMEDIATE")
        if action == "approve" and bid is not None and ticket.startswith("manual-"):
            accept_draft(c, s, item, ticket, now)
        row = c.execute(
            """SELECT s.*, l.ends AS listing_end FROM snipes s
                   LEFT JOIN listings l ON l.item_id=s.item_id AND l.kind=COALESCE(s.manual_kind,'psa')
                   WHERE s.item_id=? AND s.ticket=?""",
            (item, ticket),
        ).fetchone()
        if not row:
            raise Refused("This proposal changed. Review it again.")
        q = dict(row)
        if action == "release":
            if not releasable(q):
                raise Refused("This reservation cannot be released yet.")
            c.execute("UPDATE snipes SET state='closed',updated=? WHERE ticket=?", (now, ticket))
            return None
        if q["state"] != "review" or action not in ("approve", "skip"):
            raise Refused("This snipe is no longer awaiting a decision.")
        if action == "skip":
            c.execute("UPDATE snipes SET state='skipped',updated=? WHERE ticket=?", (now, ticket))
            return None
        _, held, prints = reserved(c)
        if q["want_id"] in held or overlaps(q["printing"], prints):
            raise Refused("Another snipe for this want is still reserved.")
        limits = current(c, db, s, q)
        if not limits:
            raise Refused("The listing, market or want changed. Wait for a new sweep.")
        if bid is not None:
            if not re.fullmatch(r"[0-9]{1,7}(?:[.][0-9]{1,2})?", bid.strip()):
                raise Refused("Enter a USD bid like 25 or 25.50.")
            q["bid"] = int(Decimal(bid.strip()) * 100)
        if not limits.allows(q["bid"]):
            raise Refused("The bid is below the next minimum for this auction.")
        c.execute(
            "UPDATE snipes SET state='checking',bid=?,updated=?,gixen_account=? WHERE ticket=?",
            (q["bid"], now, fingerprint(s.snipes.username), ticket),
        )

    return q | {"updated": now}


def submit(db: DB, s: Settings, q: dict) -> None:
    """Run once after sending the approval response. Never replay a possible submission."""
    item, ticket, now = q["item_id"], q["ticket"], q["updated"]

    def ready() -> bool:
        # Failures here are known to precede Add, including a failed database commit.
        try:
            if time.time() - now > 90:
                return False
            listing = db.one(
                "SELECT * FROM listings WHERE item_id=? AND kind=?",
                item,
                q.get("manual_kind") or "psa",
            )
            if not listing or not has_recipient(db, s) or not live(s, q, dict(listing)):
                return False
            with db.tx() as c:
                c.execute("BEGIN IMMEDIATE")
                limits = current(c, db, s, q)
                if not has_recipient(db, s):
                    return False
                if time.time() - now > 120 or not limits or not limits.allows(q["bid"]):
                    return False
                return (
                    c.execute(
                        """UPDATE snipes SET state='sending', updated=?
                                  WHERE ticket=? AND state='checking' AND bid=? AND delivery=?""",
                        (int(time.time()), ticket, q["bid"], q["delivery"]),
                    ).rowcount
                    == 1
                )
        except Exception:
            return False

    try:
        state = gixen.schedule(s.snipes, item, q["bid"], ready)
    except Exception:
        # Includes process failures after approval. Keep the money reserved if we may have sent it.
        state = "uncertain"
    db.run(
        """UPDATE snipes SET state=?,notified=0,notifying_until=0,updated=?
              WHERE ticket=? AND state IN ('checking','sending')""",
        state,
        int(time.time()),
        ticket,
    )
    tell(db, s, item=item)
