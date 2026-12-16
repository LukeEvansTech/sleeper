"""Slabs worth telling about the moment they are listed: a PSA 10 under $50 (value.bargain), and the
first PSA 10 ever seen of a card. Full sweeps are hours apart, so ``watch`` also reads eBay's newest
PSA 10 listings five times an hour, a few calls a time, and sweeps at once a want one may belong to.
"""

import datetime as dt
import json
import logging
import re
from collections import Counter
from collections.abc import Callable

from fieldkit import scheduler

from . import match, pricecharting, quota, slab, value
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
    # every Pokémon PSA 10 is a page each few minutes, so only the cheap ones to buy now; a first
    # one of a card waits for the full sweep
    match.search_url("psa 10 pokemon", newest=True, under=value.UNDER),
)
# A listing that shows a PSA 10 of its want exists: not a blocked one (another grader's, another
# finish), one whose photo is another print (once its own photos were read), or one whose label read found a bare card.
REAL = (
    "l.kind = 'psa' AND l.star NOT LIKE 'g%' "
    "AND l.item_id NOT IN (SELECT item_id FROM blocked) "
    "AND (coalesce(json_extract(l.art, '$.verdict'), '') NOT IN ('differs', 'unwanted') "
    "OR l.active AND coalesce(json_extract(l.art, '$.retry'), 0)) "
    "AND NOT coalesce(json_extract(l.slab, '$.hold'), 0) "
    "AND NOT (coalesce(json_extract(l.slab, '$.grader'), '') = 'NONE' "
    "AND coalesce(json_extract(l.slab, '$.sure'), 0))"
)
SPARE = 150  # eBay calls kept beyond the next full sweep's: a look and the wants swept after it
WANTS = 10  # wants swept after one look, two searches each and up to 25 photo reads in all


def unsold(db: DB) -> Callable[[dict, str], bool]:
    """Was no PSA 10 of a want ever sold? Prints split from one want share their sales, so for
    those only a sale in the listing's star bucket counts."""
    sales: dict[int, set[str]] = {}
    for r in db.all("SELECT want_id, star FROM sold WHERE kind = 'psa' AND star NOT LIKE 'g%'"):
        sales.setdefault(r["want_id"], set()).add(r["star"])
    prints = Counter(match.comp_id(w) for w in db.wants())

    def check(w: dict, star: str) -> bool:
        stars = sales.get(match.comp_id(w), set())
        return star not in stars if prints[match.comp_id(w)] > 1 else not stars

    return check


def candidates(db: DB, run_id: int) -> dict[int, list]:
    """The listings in this sweep that may be the first PSA 10 of a want, before their labels count.
    A want under a day old when one was listed does not count: its first sweep finds what was
    there already. For two days, so that an alert that failed is tried again."""
    since = (dt.datetime.now() - dt.timedelta(days=2)).isoformat(timespec="seconds")
    told = {r["item_id"] for r in db.all("SELECT item_id FROM alerts WHERE kind = 'psa'")}
    seen: dict[int, list] = {}
    for r in db.all(
        "SELECT l.*, julianday(l.first_seen) - julianday(w.created) > 1 AS settled "  # nosec B608
        f"FROM listings l JOIN wants w ON w.id = l.want_id WHERE {REAL}"
    ):
        seen.setdefault(r["want_id"], []).append(r)
    never_sold = unsold(db)
    out = {}
    for w in db.wants():
        rows = seen.get(w["_id"], [])
        if not rows or any(r["item_id"] in told for r in rows):
            continue
        began = min(r["first_run"] or 0 for r in rows)  # none on the oldest rows
        out[w["_id"]] = [
            r
            for r in rows
            if r["active"] and r["last_run"] == run_id and r["first_run"] == began
            if r["settled"] and r["first_seen"] >= since and never_sold(w, r["star"])
        ]
    return out


def first(db: DB, s: Settings, run_id: int) -> set[str]:
    """The listings of this sweep that are the first PSA 10 seen of their card, the cheapest where
    several came at once."""
    wants = {w["_id"]: w for w in db.wants()}
    out = set()
    for wid, rows in candidates(db, run_id).items():
        new = [r for r in rows if _photo_ok(r) and _label_ok(r, wants[wid], s)]
        if new:
            out.add(min(new, key=lambda r: r["usd"] + (r["ship"] or 0))["item_id"])
    return out


def _photo_ok(r) -> bool:
    """Was the photo looked at, and not found to be another print?"""
    return bool(r["art"]) and json.loads(r["art"]).get("verdict") not in ("differs", "unwanted")


def _label_ok(r, w: dict, s: Settings) -> bool:
    """Was the slab's label read and nothing wrong found? A read that failed does not hold it."""
    read = json.loads(r["slab"]) if r["slab"] else None
    if read is None:
        return not s.common.llm_url
    held = read.get("hold") or read.get("pending")
    return not held and ("failed" in read or not slab.wrong(read, w, r["star"]))


def never(db: DB) -> set[int]:
    """The wants no PSA 10 has been seen for sale of."""
    seen = {
        r["want_id"]
        for r in db.all(f"SELECT DISTINCT l.want_id FROM listings l WHERE {REAL}")  # nosec B608
    }
    return {w["_id"] for w in db.wants()} - seen


def names(q: str, title: str) -> bool:
    """Does a title hold the words of a search: each one, and one of every (a,b) group?"""
    t = title.lower()
    terms = re.findall(r'-?"[^"]*"|-?\([^)]*\)|\S+', q.lower())
    return all(
        any(x.strip(' "') in t for x in term.strip("()").split(","))
        for term in terms
        if not term.startswith("-")
    )


def look(db: DB, s: Settings, start: Callable[..., object], tried: Counter, source=None) -> None:
    """Read the newest PSA 10 listings and sweep the wants of those worth an alert. ``tried`` holds
    the listings swept for and how often: one that search leaves out, or fails on, gets three goes
    at its price.
    """
    # before the first summary alert, or when the calls left are for the next full sweep
    if not db.get("baseline_done", False) or quota.short(db, s, SPARE):
        return
    wants = [(w, q) for w in db.watched() for kind, q in match.searches(w) if kind == "psa"]
    known = {r["item_id"]: r for r in db.all("SELECT * FROM listings WHERE kind = 'psa'")}
    rare, never_sold, skip = (
        never(db),
        unsold(db),
        db.blocked() | {k for k, n in tried.items() if n >= 3},
    )
    hits: dict[str, set[int]] = {}
    b = source or BrowseAPI(s.ebay_client_id, s.ebay_client_secret, tries=1)
    for url in QUERIES:
        for r in b.search(url) or []:
            usd, ship = match.money(r["price"]), match.shipping(r["text"])
            new = {
                "kind": "psa",
                "usd": usd,
                "ship": ship,
                "auction": bool(re.search(r"\d+ bids?", r["text"])),
            }
            at = f"{r['id']} {usd + (ship or 0):g}"
            for w, q in wants if not {r["id"], at} & skip else []:
                if not (names(q, r["title"]) and match.keep(w, "psa", r["title"], r["text"])):
                    continue
                star = match.bucket(w, "psa", r["title"])
                old = known.get(r["id"])
                cheap = value.bargain({**new, "star": star}) and not (old and value.bargain(old))
                rare_one = old is None and w["_id"] in rare and star[:1] != "g"
                if cheap or (rare_one and never_sold(w, star)):
                    # prints that share a search are told apart only when swept together
                    hits.setdefault(at, set()).update(x["_id"] for x, p in wants if p == q)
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
