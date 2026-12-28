"""Slabs worth telling about the moment they are listed: a PSA 10 under $50 (value.bargain; $60 for
a paused want, the one thing it is told of), and
one of a card few PSA 10s have turned up of. Full sweeps are hours apart, so ``watch`` also reads eBay's newest
PSA 10 listings up to five times an hour, a few calls a time, and sweeps at once a want one may belong to.
"""

import datetime as dt
import json
import logging
import re
from collections import Counter
from collections.abc import Callable, Iterable

from fieldkit import scheduler

from . import match, pricecharting, printings, quota, slab, value
from .config import Settings
from .db import DB
from .ebay_api import BrowseAPI

log = logging.getLogger(__name__)
TRIGGER = "new slab"
EVERY = "5-45/10 * * * *"  # none just before the hour: a full sweep starting then is refused
# shortcut: a fixed search for each game, add one for a game not among them
QUERIES = (
    match.search_url('psa 10 (mtg,magic,"final fantasy",airbender)', newest=True),
    match.search_url('psa 10 "union arena"', newest=True),
    match.search_url('psa 10 "dragon ball"', newest=True),
    # every Pokémon PSA 10 is a page each few minutes, so only the cheap ones to buy now; one of a
    # scarce card waits for the full sweep
    match.search_url("psa 10 pokemon", newest=True, under=value.ASLEEP),
)
# A listing that shows a PSA 10 of its want exists: not a blocked one (another grader's, another
# finish), one whose photo is another print (once its own photos were read), or one whose label read found a bare card.
REAL = (
    "l.kind = 'psa' AND l.star NOT LIKE 'g%' AND l.item_id NOT LIKE 'ct%' "
    "AND l.item_id NOT IN (SELECT item_id FROM blocked) "
    "AND (coalesce(json_extract(l.art, '$.verdict'), '') NOT IN ('differs', 'unwanted') "
    "OR l.active AND coalesce(json_extract(l.art, '$.retry'), 0)) "
    "AND NOT coalesce(json_extract(l.slab, '$.hold'), 0) "
    "AND NOT (coalesce(json_extract(l.slab, '$.grader'), '') = 'NONE' "
    "AND coalesce(json_extract(l.slab, '$.sure'), 0))"
)
SCARCE = 5  # tell of a new PSA 10 until this many of its card have turned up
START = "scarce_from"  # kv: the first sweep with that rule
WANTS = 10  # wants swept after one look, two searches each and up to 25 photo reads in all


def turned_up(db: DB) -> Callable[..., set[str]]:
    """The PSA 10s of a want that have turned up so far, listed (but for the ``new`` ones) or sold,
    each eBay item once. Prints split from one want share their sales, so for those only a sale in
    the star bucket counts."""
    listed: dict[int, set[str]] = {}
    for r in db.all(f"SELECT l.item_id, l.want_id FROM listings l WHERE {REAL}"):  # nosec B608
        listed.setdefault(r["want_id"], set()).add(r["item_id"])
    sales: dict[int, list] = {}
    for r in db.all("SELECT * FROM sold WHERE kind = 'psa' AND star NOT LIKE 'g%'"):
        sales.setdefault(r["want_id"], []).append(r)
    prints = Counter(match.comp_id(w) for w in db.wants())

    def of(w: dict, star: str, new: Iterable[str] = ()) -> set[str]:
        comp = match.comp_id(w)
        sold = {r["item_id"] for r in sales.get(comp, []) if prints[comp] < 2 or r["star"] == star}
        return listed.get(w["_id"], set()) - set(new) | sold

    return of


def candidates(db: DB, run_id: int) -> dict[int, list]:
    """The new listings in this sweep of each want that few PSA 10s have turned up of, before their
    labels count. Those listed with one already told are not new. A want under a day old when one
    was listed does not count: its first sweep finds what was there already. For two days, so that
    an alert that failed is tried again."""
    start = db.get(START, None)
    if start is None:  # what was listed before this rule existed is not news
        db.put(START, start := run_id)
    since = (dt.datetime.now() - dt.timedelta(days=2)).isoformat(timespec="seconds")
    told = {r["item_id"] for r in db.all("SELECT item_id FROM alerts WHERE kind = 'psa'")}
    seen: dict[int, list] = {}
    for r in db.all(
        "SELECT l.*, julianday(l.first_seen) - julianday(w.created) > 1 AS settled "  # nosec B608
        f"FROM listings l JOIN wants w ON w.id = l.want_id WHERE {REAL}"
    ):
        seen.setdefault(r["want_id"], []).append(r)
    known = turned_up(db)
    out = {}
    for w in db.wants():
        rows = seen.get(w["_id"], [])
        last = max((r["first_run"] or 0 for r in rows if r["item_id"] in told), default=0)
        new = [
            r
            for r in rows
            if r["active"] and r["last_run"] == run_id and (r["first_run"] or 0) > last
            if r["first_run"] >= start and r["settled"] and r["first_seen"] >= since
        ]
        ids = {r["item_id"] for r in new}
        new = [r for r in new if len(known(w, r["star"], ids)) < SCARCE]
        if new:
            out[w["_id"]] = new
    return out


def scarce(db: DB, s: Settings, run_id: int) -> dict[str, str]:
    """The listings of this sweep to tell of because few PSA 10s of their card have turned up, and
    what to call each: the cheapest where several came at once, an earlier one (its alert failed)
    before a later one."""
    wants = {w["_id"]: w for w in db.wants()}
    known = turned_up(db)
    kept = printings.kept(db)
    out = {}
    for wid, rows in candidates(db, run_id).items():
        new = [r for r in rows if photo_ok(r, kept) and label_ok(r, wants[wid], s)]
        if new:
            r = min(new, key=lambda r: (r["first_run"], r["usd"] + (r["ship"] or 0)))
            before = known(wants[wid], r["star"], [x["item_id"] for x in rows])
            out[r["item_id"]] = "rare PSA 10" if before else "first PSA 10"
    return out


def photo_ok(r, kept: dict[str, int]) -> bool:
    """Was the photo looked at, and not found to be another print? One put back on its want
    (``printings.kept``) has no photo check."""
    if kept.get(r["item_id"]) == r["want_id"]:
        return True
    return bool(r["art"]) and json.loads(r["art"]).get("verdict") not in ("differs", "unwanted")


def label_ok(r, w: dict, s: Settings) -> bool:
    """Was the slab's label read and nothing wrong found? A read that failed does not hold it."""
    read = json.loads(r["slab"]) if r["slab"] else None
    if read is None:
        return not s.common.llm_url
    held = read.get("hold") or read.get("pending")
    return not held and ("failed" in read or not slab.wrong(read, w, r["star"]))


def names(q: str, title: str) -> bool:
    """Does a title hold the words of a search: each one, and one of every (a,b) group?"""
    t = match.unaccent(title.lower()).replace("’", "'")
    terms = re.findall(r'-?"[^"]*"|-?\([^)]*\)|\S+', match.unaccent(q.lower()).replace("’", "'"))
    return all(
        any(x.strip(' "') in t for x in term.strip("()").split(","))
        for term in terms
        if not term.startswith("-")
    )


MAX_FAILURES = 3


def due(r: dict, w: dict, previous: float | None, was_deal: int | None = 1) -> bool:
    """Repeat at ten percent off, when the delivered price first crosses the limit for this want, or
    when one told of for another reason is now a deal. A paused want has the first two alone."""
    limit = value.under(w)
    return (
        previous is None
        or r["usd"] + (r["ship"] or 0) <= previous * 0.9
        or (previous >= limit and r["deal"] and value.bargain(r, limit))
        or bool(r["deal"] and not was_deal and w.get("_enabled", True))
    )


def _cents(r: dict) -> int:
    return round((r["usd"] + (r["ship"] or 0)) * 100)


def can_retry(db: DB, r: dict) -> bool:
    return not db.one(
        "SELECT 1 FROM paused_deliveries WHERE item_id=? AND cents=? AND failures>=?",
        r["item_id"],
        _cents(r),
        MAX_FAILURES,
    )


def delivered(db: DB, r: dict, result: str) -> None:
    """Other matching wants share the same budget. Off means no automatic retries."""
    if result == "sent":
        db.run("DELETE FROM paused_deliveries WHERE item_id=?", r["item_id"])
        return
    db.run(
        """INSERT INTO paused_deliveries VALUES(?,?,?)
           ON CONFLICT(item_id,cents) DO UPDATE SET failures=failures+excluded.failures""",
        r["item_id"],
        _cents(r),
        1 if result.startswith("failed") else MAX_FAILURES,
    )


def _paused_attempt(w, offer, previous, failed, at):
    """A retry gets its own search attempts, even when the original search used its last one."""
    if not value.bargain(offer, value.under(w)) or not due(offer, w, previous):
        return None
    if failed >= MAX_FAILURES:
        return None
    return f"{at} retry {failed}" if failed else at


def look(db: DB, s: Settings, start: Callable[..., object], tried: Counter, source=None) -> None:
    """Read the newest PSA 10 listings and sweep the wants of those worth an alert. ``tried`` holds
    the listings swept for and how often: one that search leaves out, or fails on, gets three goes
    at its price.
    """
    # before the first summary alert, or when the calls left are for the next full sweep
    if not db.get("baseline_done", False) or not quota.optional(db, s):
        return
    wants = [
        (w, q) for w in db.watched() + db.asleep() for kind, q in match.searches(w) if kind == "psa"
    ]
    known = {r["item_id"]: r for r in db.all("SELECT * FROM listings WHERE kind = 'psa'")}
    turned = turned_up(db)
    skip, off = db.blocked(), printings.wrong(db, s)
    failures: dict[str, dict[int, int]] = {}
    for row in db.all("SELECT * FROM paused_deliveries"):
        failures.setdefault(row["item_id"], {})[row["cents"]] = row["failures"]
    sent = {
        r["item_id"]: r["usd"] for r in db.all("SELECT item_id,usd FROM alerts WHERE kind='psa'")
    }
    hits: dict[str, set[int]] = {}
    b = source or BrowseAPI(s.ebay_client_id, s.ebay_client_secret, tries=1)
    for url in QUERIES:
        for r in b.search(url) or []:
            if r["id"] in skip:
                continue
            try:
                usd, (ship, bids, *_) = match.money(r["price"]), match.terms(r)
            except (ValueError, OverflowError) as e:
                log.warning("listing %s skipped: not readable (%s)", r["id"], type(e).__name__)
                continue
            new = {
                "kind": "psa",
                "usd": usd,
                "ship": ship,
                "auction": bool(bids),
            }
            at = f"{r['id']} {usd + (ship or 0):g}"
            for w, q in wants:
                if r["id"] in off.get(w["_id"], ()):
                    continue
                if not (names(q, r["title"]) and match.keep(w, "psa", r["title"], r["text"])):
                    continue
                star = match.bucket(w, "psa", r["title"])
                old = known.get(r["id"])
                if old and not (w["_enabled"] or old["active"]):
                    old = None  # retired by the pause or the last full sweep, perhaps never told
                limit = value.under(w)
                cheap = value.bargain({**new, "star": star}, limit) and not (
                    old and value.bargain(old, limit)
                )
                new_one = old is None and star[:1] != "g" and w["_enabled"]  # asleep: bargains only
                attempt = at
                if not w["_enabled"]:
                    offer = {**new, "star": star, "deal": True}
                    attempt = _paused_attempt(
                        w,
                        offer,
                        sent.get(r["id"]),
                        failures.get(r["id"], {}).get(_cents(offer), 0),
                        at,
                    )
                    if attempt is None:
                        continue
                    cheap = cheap or r["id"] in failures or r["id"] in sent
                if tried[attempt] >= 3:
                    continue
                if cheap or (new_one and len(turned(w, star)) < SCARCE):
                    # prints that share a search are told apart only when swept together
                    hits.setdefault(attempt, set()).update(x["_id"] for x, p in wants if p == q)
    while len(set().union(*hits.values())) > WANTS and len(hits) > 1:
        hits.popitem()  # the rest wait for the next look
    # refused while another sweep runs: the listings stay untried for the next look
    if hits and start(TRIGGER, sorted(set().union(*hits.values()))):
        log.info("new slabs to sweep for: %s", ", ".join(hits))
        tried.update(list(hits))


def watch(db: DB, s: Settings, start: Callable[..., object]) -> None:
    """Start what runs between sweeps: the sold prices, and the look at eBay's newest, which needs
    its API's newest-first search."""
    pricecharting.watch(db, s)
    tried: Counter = Counter()
    if s.ebay_api:
        scheduler.start(
            EVERY, s.common.timezone, lambda: look(db, s, start, tried), name="new slabs"
        )
