"""JSON for the page search and a phone app: the same listings, deal page and wants the web pages show.

Every route sits under /api/v1 and answers with the figures the pages print, so the two never
disagree. Like the pages it has no login: reach is limited by where the app is served.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass
from typing import Any, Callable

from fastapi import FastAPI, HTTPException, Query, Request
from fieldkit import api, chart, scheduler

from . import (
    accounts,
    cards,
    checklists,
    find,
    grading,
    grading_web,
    health,
    match,
    owned,
    photos,
    pictures,
    tcgplayer,
    trend,
    watchlist,
)
from .config import Settings
from .db import DB
from .groups import SECTIONS, ordered_sets, section

# The same two things web.py names: a deal whose photo shows another card stays off the lists,
# and the kv key holding the order the pages list sets in.
SHOWN = "coalesce(json_extract(art, '$.verdict'), '') != 'differs'"
SET_ORDER = "set_order"
RATING_ORDER = {"great": 0, "good": 1, "unknown": 2, "fair": 3, "high": 4}


LISTING_LIMIT = 400


@dataclass(frozen=True)
class Views:
    """What web.py already works out for its pages, handed over so the API reuses it."""

    listed: Callable[..., dict]
    ended: Callable[..., dict]
    deal: Callable[[str, str], dict]
    block: Callable[[str, str], None]
    scored: Callable[[list[dict]], list[dict]]
    skipped: Callable[[dict], set[str]]


def stamp(local: str | None) -> str | None:
    """A sweep's naive local time with its UTC offset, so a phone in another zone reads it right."""
    if not local:
        return None
    try:
        return dt.datetime.fromisoformat(str(local)).astimezone().isoformat(timespec="seconds")
    except ValueError:
        return None


def utc(when: str | None) -> str | None:
    """A timestamp SQLite wrote in UTC ('2026-11-04 09:10:00') as an ISO instant with its offset."""
    if not when:
        return None
    try:
        at = dt.datetime.fromisoformat(str(when))
    except ValueError:
        return None
    return (at if at.tzinfo else at.replace(tzinfo=dt.timezone.utc)).isoformat(timespec="seconds")


def image(src: str, size: int) -> str:
    return re.sub(r"s-l\d+\.", f"s-l{size}.", src or "")


def outcome_json(r: dict) -> dict | None:
    o = r.get("outcome")
    if not o:
        return None
    return {
        "status": o["status"],
        "ended": o.get("ended_at"),
        # eBay shows a closing price for an auction only: a fixed-price sale leaves its asking price
        "final": o.get("final_usd") if r.get("auction") and o.get("bids") else None,
        "asking": o.get("final_usd") if not r.get("auction") else None,
        "bids": o.get("bids"),
        "hindsight": r.get("hindsight"),
    }


def listing_json(
    r: dict, since: str, gixen: Callable[[str, float | None], str], owned_now: dict[int, dict]
) -> dict[str, Any]:
    """One listing as a tile shows it. USD totals include known delivery. CardTrader quotes exclude fees and delivery.
    ``owned_now`` is db.owned(), read once per request, for the Owned button of its want."""
    v, w = r["v"], r["want"]
    live = bool(r.get("active")) and not r.get("outcome")
    shop = "TCGplayer" if r["item_id"].startswith(tcgplayer.PREFIX) else "eBay"
    if r["item_id"].startswith("ct"):
        shop = "CardTrader"
    label = "Raw" if r["kind"] == "raw" else match.label(r["kind"], r["star"])
    return {
        "item_id": r["item_id"],
        "shop": shop,
        "seller_info": json.loads(r["seller_info"]) if r.get("seller_info") else None,
        "quote_currency": r.get("cur") if shop == "CardTrader" else None,
        "kind_label": f"{label} {match.star_label(r['star'])}".strip(),
        "kind": r["kind"],
        "title": r["title"],
        "want": {
            "id": w["_id"],
            "name": w.get("who", ""),
            "set": w.get("set", ""),
            "own": owned.own_button(w["_id"], owned_now),
        },
        "franchise": cards.of(w),
        "section": section(r),
        # my copy of the card that is furthest along, worded as on Wants; empty for none
        "mark": r.get("mark", ""),
        "star": r.get("star") or "",
        "image": pictures.url(r),
        "image_full": pictures.preview(r),
        "price": r["usd"],
        "delivery": r.get("ship"),
        "total": v.total,
        "ceiling": r.get("cap"),
        "rating": v.rating,
        "headline": v.headline,
        "advice": v.advice,
        # a deal whose photo shows another card is off the deals list, so it is no deal here either
        "deal": bool(r.get("deal")) and (r.get("artd") or {}).get("verdict") != "differs",
        "steal": bool(v.steal),
        "auction": bool(r.get("auction")),
        "offers": bool(r.get("obo")),
        "bids": r.get("bids") or "",
        "time_left": r.get("time_left") or "",
        "ends": stamp(r.get("ends")),
        "max_bid": v.snipe if r.get("auction") and live else None,
        "median": v.median,
        "low": v.low,
        "high": v.high,
        "gem": v.gem if r["kind"] == "raw" else None,
        "gem_own": bool(v.gem_own),
        "pop": list(v.pop) if v.pop else None,
        "caution": match.caution(w, r["kind"]),
        "art": (r.get("artd") or {}).get("verdict") or "",
        "first_seen": stamp(r.get("first_seen")),
        "last_seen": stamp(r.get("last_seen")),
        "new": str(r.get("first_seen") or "") >= since,
        "active": bool(r.get("active")),
        "ebay_url": tcgplayer.listing_url(r["item_id"], w),  # the phone’s buy link for all shops
        "gixen_url": (
            r.get("review") or gixen(r["item_id"], r.get("gixen_bid"))
            if r.get("auction") and live
            else None
        ),
        "outcome": outcome_json(r),
    }


def want_counts(db: DB) -> dict[int, tuple[int, int]]:
    """Live listings and deals on Wants, in quick search and on the phone."""
    return {
        r["want_id"]: (r["n"], r["d"] or 0)
        for r in db.all(
            f"SELECT want_id, count(*) AS n, sum(deal AND {SHOWN}) AS d FROM feed_listings WHERE active = 1 "
            "GROUP BY want_id"
        )
    }


def held_key(word: str) -> str:
    """none, submit or grading for the state word of my copy that is furthest along."""
    return next(k for k, fits in grading_web.HELD.items() if fits(word))


def ended_counts(rows: list[dict]) -> dict:
    """Totals cover the entire search, even when the page holds only a few of its rows."""
    sold = sum(1 for r in rows if r["outcome"]["status"] == "sold")
    tally = {
        k: sum(1 for r in rows if (r.get("hindsight") or {}).get("result") == k)
        for k in ("open", "range", "lost")
    }
    return {"rows": rows, "total": len(rows), "sold": sold, "tally": tally}


def views_json(items: list[dict]) -> dict[str, Any]:
    """What every list adds for the Cards view: its franchise headings and the switch's words."""
    return {"franchises": cards.order(items), "view_labels": cards.VIEW_LABELS}


def trend_json(p: dict) -> dict[str, Any]:
    """One price trend panel as figures: the sales the page plots, its axis and level lines."""
    drawn = p["chart"]
    out: dict[str, Any] = {
        "title": p["heading"],
        "sentence": p["text"],
        "tone": "plain",  # the page colours no trend either
        "empty_text": None if drawn else p["empty_text"],
        "points": [],
        "line": None,
        "ticks": [],
        "refs": [],
    }
    if not drawn:
        return out
    sales, line = drawn["series"][1], drawn["series"][0]
    # the chart's own dots, in the order it sorted the sales, carry the page's hover words
    order = sorted(p["sales"], key=lambda s: s[0])
    out["points"] = [
        {"at": s[0], "value": s[1], "label": d["title"]} for s, d in zip(order, sales["dots"])
    ]
    out["line"] = {
        "label": line["name"],
        "points": [
            {"at": at.isoformat(), "value": v}
            for at, v in chart.rolling_median(p["sales"], trend.SMOOTH)
        ],
    }
    low = p["low"]
    values = [s[1] for s in p["sales"]] + ([low] if low else [])
    ys = chart.value_ticks(min(values), max(values))  # as chart.line placed its axis
    out["ticks"] = [{"value": v, "label": y["label"]} for v, y in zip(ys, drawn["y"])]
    if low:
        label = trend.ref_label(low)
        out["refs"] = [{"label": label, "value": low, "value_label": chart.amount(low, "$")}]
    return out


def owned_json(c: dict) -> dict[str, Any]:
    """One row of the Owned page. value is one copy's worth: the median of recent PSA 10 sales
    ("sold") or a price guide's market price ("market"); null shows NO_PRICE."""
    w, v = c["w"], c["value"]
    return {
        "want_id": w["_id"],
        "name": w["who"],
        "set": w.get("set", ""),
        "cards": w.get("cards") or "",
        "grade": c["grade"],
        "copies": c["copies"],
        "owned_on": c.get("owned_on"),
        "image": f"/refs/{c['art']}" if c["art"] else "",
        "franchise": cards.of(w),
        "value": v
        and {
            "usd": v["usd"],
            "source": v["source"],
            "sales": v.get("n"),
            "as_of": v.get("last") or None,
            # the page's words beside the price, before its date
            "note": f"median of {v['n']} sales" if v["source"] == "sold" else "Collectr market",
        },
    }


def grading_card_json(c: dict) -> dict[str, Any]:
    """One card of the Grading page: name is as read, else PSA's line as written (read false)."""
    return {
        "id": c["id"],
        "name": c["name"] or c["line"],
        "read": bool(c["name"]),
        "line": c["line"],
        "game": c["game"],
        "set": c["set_name"],
        "number": c["number"],
        "variant": c["variant"],
        "grade": c["grade"] or None,
        "state": c["state"],
        "state_text": grading.STATE_WORDS.get(c["state"], c["state"]),
        "owner": c["owner"],
        "mine": c["owner"] == grading.ME,
        "image": f"/refs/{c['art']}" if c["art"] else "",
        "franchise": c["franchise"],
    }


def add_routes(  # pylint: disable=too-many-locals,too-many-statements
    app: FastAPI,
    db: DB,
    s: Settings,
    views: Views,
    new_since: Callable[[], str],
    new_hours: int,
    gixen: Callable[[str, float | None], str],
) -> None:
    # GET /api/v1/status, runs and notifications, the phones' device routes, {"error": ...} for
    # every failure under /api/v1, and which phone app versions call it (for /metrics)
    api.deadline_reminders(
        app,
        db,
        windows=watchlist.WINDOWS,
        schedule=(
            "Email and phone alerts for saved auctions. Auctions with a bid already set "
            "are skipped."
        ),
    )
    api.mount(
        app,
        name="sleeper",
        version=s.common.version,
        db=db,
        next_run=lambda: scheduler.next_time(s.schedule, s.common.timezone),
        delivered=health.DELIVERED,  # the gauge's condition, so the phone and the alert agree
        common=s.common,
        device_account=accounts.signed_in if s.require_account else None,
        sources=health.SOURCES,
    )

    watchlist.add_routes(app, db)

    def make_tile(index: watchlist.Index | None = None) -> Callable[[dict], dict]:
        marks = index or watchlist.Index(db, s)
        since, mine = new_since(), db.owned()
        return lambda r: marks.mark(listing_json(r, since, gixen, mine))

    @app.get("/api/v1/watchlist")
    def watching() -> dict:
        index = watchlist.Index(db, s)
        data = index.page(db, s)
        tile = make_tile(index)
        data["favourites"] = [tile(r) for r in views.scored(data["favourites"])]
        return data

    @app.get("/api/search")
    def search() -> dict:
        """What the Cmd-K search filters in the browser: every want and every live deal."""
        counts = want_counts(db)
        wants_out = []
        for w in db.wants():
            refs = photos.refs_for(w, s.refs_dir)
            kept = [r for r in refs if r.name not in views.skipped(w)] or refs
            n, d = counts.get(w["_id"], (0, 0))
            wants_out.append(
                {
                    "name": w["who"],
                    "set": w.get("set", ""),
                    "href": f"/?want={w['_id']}&show=all",
                    "img": f"/refs/{kept[0].name}" if kept else "",
                    "side": f"{d} deal{'s' if d != 1 else ''}, {n} live",
                }
            )
        deals = views.scored(
            [
                dict(r)
                for r in db.all(
                    f"SELECT * FROM feed_listings WHERE active = 1 AND deal = 1 AND {SHOWN}"
                )
            ]
        )
        deals.sort(key=lambda r: (RATING_ORDER.get(r["v"].rating, 9), r["v"].total))
        deals_out = [
            {
                "name": r["want"]["who"],
                "set": r["want"].get("set", ""),
                "kind": match.label(r["kind"], r["star"]).lower(),
                "href": f"/deal/{r['item_id']}/{r['kind']}",
                "img": image(r["img"], 140) or r.get("card_art", ""),
                "side": f"${r['v'].total:,.2f} {r['v'].rating}",
            }
            for r in deals
        ]
        return {"wants": wants_out, "deals": deals_out}

    def listing_page(rows: list[dict], offset: int) -> dict:
        tile = make_tile()
        end = offset + LISTING_LIMIT
        shown = [tile(r) for r in rows[offset:end]]
        more = {"next_offset": end} if end < len(rows) else {}
        return {"deals": shown, **more, **views_json(shown)}

    @app.get("/api/v1/deals")
    def deals(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        show: str = "deals",
        want: int = 0,
        set: str = "",  # pylint: disable=redefined-builtin
        kind: str = "",
        buy: str = "",
        sort: str = "",
        max: str = "",  # pylint: disable=redefined-builtin
        q: str = "",
        held: str = "",
        offset: int = Query(0, ge=0),
    ) -> dict:
        """Live listings. show: deals, new (deals first seen in the last day) or all. Sort defaults
        to newest on the new view and best elsewhere. q keeps the listings find.matches. held
        keeps the cards with that much in hand (none, submit, grading), as /api/v1/wants words it.
        """
        got = views.listed(
            show, want, set, kind, buy, sort or ("new" if show == "new" else ""), max, q, held
        )
        last = db.one("SELECT * FROM runs ORDER BY id DESC LIMIT 1")
        rows = got["rows"]
        return {
            "version": s.common.version,
            "show": got["show"],
            "sort": got["sort"],
            "kind": got["kind"],
            "buy": got["buy"],
            "max": got["cap"] or None,
            "new_hours": new_hours,
            "total": len(rows),
            "counts": got["counts"],
            "sets": ordered_sets((w.get("set", "") for w in db.wants()), db.get(SET_ORDER, [])),
            "last_sweep": (
                {
                    "status": last["status"],
                    "started": utc(last["started"]),
                    "listings": last["listings"],
                    # for a sweep cut short: what it still did and when the next one is
                    "note": health.note(s, last) or None,
                }
                if last
                else None
            ),
            **listing_page(rows, offset),
            # one card's page files its listings under these, in this order
            "sections": list(SECTIONS) if got["want"] else [],
            "cardtrader": got["cardtrader"],
            # one card's printing, as rows of badges, and its finish alone for older phones
            **got["printing"],
        }

    @app.get("/api/v1/deals/{item_id}/{kind}")
    def deal(item_id: str, kind: str) -> dict:
        """One listing with its reasons, photos, sold prices and the card's other live listings."""
        c = views.deal(item_id, kind)
        r = c["r"]
        artd = r.get("artd") or {}
        refs = ([artd["ref"]] if artd.get("ref") in c["refs"] else []) + [
            x for x in c["refs"] if x != artd.get("ref")
        ]
        alerted = c["alerted"]
        tile = make_tile()
        return tile(r) | {
            "reasons": list(r["v"].reasons),
            "limit_why": r["v"].limit_why,
            "expected": r["v"].expected,
            "photo": (f"/photos/{artd['photo']}" if artd.get("photo") else image(r["img"], 1600)),
            # every photo of the listing at full size, the seller's order: for judging it for grading
            "gallery": pictures.gallery(r),
            "art_score": artd.get("score"),
            "art_print": artd.get("print") or "",
            "refs": [f"/refs/{x}" for x in refs[:3]],
            "lowest": r.get("low_usd"),
            "comps": [
                {
                    "kind": k,
                    "star": star,
                    "median": comp.median,
                    "count": comp.count,
                    "low": comp.low,
                    "high": comp.high,
                    "last": comp.last,
                }
                for k, star, comp in c["card_comps"]
            ],
            "sales": [
                {
                    "date": x["date"],
                    "kind": x["kind"],
                    "star": x["star"],
                    "price": x["usd"],
                }
                for x in c["recent"]
            ],
            "others": [tile(x) for x in c["others"]],
            "links": [
                {"label": label, "url": url} for label, url in c["links"] if "/snipes#" not in url
            ],
            "alerted": (
                {"sent": utc(alerted["sent"]), "price": alerted["usd"]} if alerted else None
            ),
        }

    @app.post("/api/v1/deals/{item_id}/{kind}/block")
    async def block(item_id: str, kind: str, request: Request) -> dict:
        """Take a listing off the live lists for good. Body: {"reason": "..."} (optional)."""
        views.deal(item_id, kind)  # 404 for a listing sleeper never saw
        try:
            body = await request.json()
        except ValueError:
            body = {}
        reason = str(body.get("reason") or "not wanted") if isinstance(body, dict) else "not wanted"
        views.block(item_id, reason)
        return {"blocked": item_id}

    @app.get("/api/v1/ended")
    def ended(q: str = "", offset: int = Query(0, ge=0)) -> dict:
        """Deals and alerts whose listing has ended, newest first, with how each finished."""
        got = views.ended(q)
        return listing_page(got.pop("rows"), offset) | got

    @app.get("/api/v1/wants")
    def wants(q: str = "") -> dict:
        """Every want with its live listing and deal counts, by set; q keeps those it matches."""
        counts = want_counts(db)
        by_set: dict[str, list[dict]] = {}
        owned_now = db.owned()
        have = grading_web.held(db, [])[0]
        # by set and card number; the phone sorts by name itself when asked
        for w in sorted(
            owned.unowned(db), key=cards.want_order
        ):  # a card Luke has is on Owned, as on the web page
            if not find.matches(q, find.want(w)):
                continue
            refs = photos.refs_for(w, s.refs_dir)
            kept = [r for r in refs if r.name not in views.skipped(w)] or refs
            n, d = counts.get(w["_id"], (0, 0))
            by_set.setdefault(w.get("set", ""), []).append(
                {
                    "id": w["_id"],
                    "name": w.get("who") or w.get("q", ""),
                    "set": w.get("set", ""),
                    "cards": w.get("cards") or "",
                    "enabled": bool(w.get("_enabled")),
                    # my copy that is furthest along, as the Wants page groups them: none (still
                    # to find), submit (a raw copy to send) or grading (sent, or back graded)
                    "held": held_key(have.get(w["_id"], "")),
                    # the card is Luke's now ("PSA 10"); null while it is still wanted
                    "owned": (owned_now.get(w["_id"]) or {}).get("grade"),
                    # shrunk: the phone draws hundreds of these at once
                    "image": f"/small/{kept[0].name}" if kept else "",
                    "image_full": f"/refs/{kept[0].name}" if kept else "",
                    "franchise": cards.of(w),
                    "own": owned.own_button(w["_id"], owned_now),
                    "live": n,
                    "deals": d,
                    # by star bucket; raw is null when raw copies are switched off for this want
                    "ceilings": {
                        "graded": w.get("max") or {},
                        # a flat raw_max sits under rawmax, as match.ceiling reads them
                        "raw": (
                            None
                            if w.get("raw") is False
                            else ({"any": w["raw_max"]} if "raw_max" in w else {})
                            | (w.get("rawmax") or {})
                        ),
                    },
                }
            )
        order = ordered_sets(by_set, db.get(SET_ORDER, []))
        listed = [x for k in order if k in by_set for x in by_set[k]]
        out: dict[str, Any] = {
            "total": sum(len(v) for v in by_set.values()),
            # wants whose settings rule out every listing their search returns (see health.py)
            "neverMatches": [x["want_id"] for x in health.never_matches(db)],
            # cards more than one enabled want searches for: each lists the want IDs that cover it
            "duplicateCards": [
                [x["want_id"] for x in d["wants"]] for d in health.duplicates(db, s.refs_dir)
            ],
            # the 1-star ceilings a want falls back on when it sets none of its own
            "defaults": db.defaults(),
            "sets": [
                {
                    "name": k,
                    "wants": v,
                }
                for k, v in ((x, by_set[x]) for x in order if x in by_set)
            ],
            "subsets": subsets([x["id"] for x in listed], q),
        }
        return views_json(listed) | out

    def subsets(listed: list[int], q: str) -> list[dict]:
        """The Wants page's Cards view: each franchise's sub-sets whole and marked, owned wants
        too, a want in none under its print set; ids in the order of ``listed``. q keeps the cards
        it matches, after the sub-sets are counted, so a search leaves the held counts as they are.
        """
        mine = db.wants()
        thumbs = photos.thumbs(mine, s.refs_dir)
        place = {x: i for i, x in enumerate(listed)}
        mine.sort(key=lambda w: (place.get(w["_id"], len(place)), cards.want_order(w)))

        def tile(w: dict) -> dict:
            pic = thumbs.get(w["_id"])
            return {
                "id": w["_id"],
                "name": w.get("who") or w.get("q", ""),
                "pic": f"/small/{pic['name']}" if pic else "",
                "closed": not w.get("_enabled"),
                "franchise": cards.of(w),
                "q": find.want(w),
            }

        def card(t: dict) -> dict:
            return {
                # null for a card that is not a want: it opens its Scryfall page
                "id": t["id"] if isinstance(t["id"], int) else None,
                "name": t["name"],
                "image": t["pic"],
                "image_full": pictures.original(t["pic"]),
                # Have raw, In grading or Have slab: my copy furthest along; empty for none
                "mark": t["caption"],
                "faded": t["closed"],
                "href": t.get("href"),
            }

        view = checklists.view(
            mine,
            grading_web.held(db, mine)[0],
            db.owned(),
            tile,
            {},
            checklists.loose(db),
            s.refs_dir,
            small=True,
        )
        out = []
        for fr, subs in view:
            sets = [
                {"title": title, "cards": kept}
                for title, tiles in subs
                if (kept := [card(t) for t in tiles if find.matches(q, t["q"])])
            ]
            if sets:
                out.append({"franchise": fr, "sets": sets})
        return out

    @app.get("/api/v1/owned")
    def owned_cards(q: str = "") -> dict:
        """The Owned page: Luke's cards with grade, day and worth, by set; q keeps those it matches."""
        got = [
            c
            for c in owned.listed(db, s.refs_dir)
            if find.matches(q, find.want(c["w"], c["grade"]))
        ]
        shown = [owned_json(c) for c in got]
        return {
            "total": len(shown),
            "worth": owned.worth_total(got) or None,
            "worth_note": owned.WORTH_NOTE,
            "no_price_text": owned.NO_PRICE,
            "cards": shown,
        } | views_json(shown)

    @app.get("/api/v1/grading")
    def grading_cards(owner: str = "", state: str = "", q: str = "") -> dict:
        """The Grading page: cards in no submission, then each submission, newest first. owner
        (mine, others) and state (grading, graded, done) as the page's filters; q keeps the cards
        find.matches, and a submission none of whose cards match is left out."""
        groups = [
            (sub, [c for c in items if find.matches(q, find.grading(c, sub))])
            for sub, items in grading_web.grouped(db, s.refs_dir, owner, state)
        ]
        loose = [grading_card_json(c) for c in groups[0][1]]
        subs = [
            {
                "id": sub["id"],
                "label": grading.label(sub),
                "grader": sub["grader"],
                "ref": sub["ref"],
                "service": sub["service"],
                "status": sub["status"],
                "sent_on": sub["sent_on"] or None,
                "cost": sub["cost"],
                "cards": [grading_card_json(c) for c in items],
            }
            for sub, items in groups[1:]
            if items or not (q or owner or state)  # as the page drops a group a filter empties
        ]
        every = loose + [c for x in subs for c in x["cards"]]
        return {
            "total": len(every),
            "unsubmitted_label": grading_web.NO_SUBMISSION,
            "unsubmitted": loose,
            "submissions": subs,
        } | views_json(every)

    @app.get("/api/v1/wants/{want_id}/trend")
    def price_trend(want_id: int, kind: str = "") -> dict:
        """The price trend panels of the listings page of a want, as figures: one per kind and star."""
        w = db.want(want_id)
        if w is None:
            raise api.Problem(404, "no such want")
        return {
            "title": trend.TITLE,
            "empty_text": trend.EMPTY,
            "figures_label": trend.FIGURES,
            "panels": [trend_json(p) for p in trend.panels(db, w, kind)],
        }

    @app.post("/api/v1/wants/{want_id}/owned")
    async def mark_owned(want_id: int, request: Request) -> dict:
        """The Owned button of a want. Body: {"grade": "PSA 10"}; a blank grade is PSA 10."""
        try:
            body = await request.json()
        except ValueError:
            body = None
        grade = body.get("grade", "") if isinstance(body, dict) else None
        if not isinstance(grade, str):
            raise api.Problem(400, 'send {"grade": "..."} as JSON')
        try:
            got = owned.mark(db, want_id, grade)
        except KeyError as exc:
            raise api.Problem(404, "no such want") from exc
        if got is None:
            raise api.Problem(409, "This card is already owned. Reload to see its grade.")
        return {"message": f"Marked owned, {got}.", "owned": got}

    @app.get("/api/v1/wants/{want_id}/explain")
    def explain(want_id: int) -> dict:
        """Run the searches of one want now and say why each row was kept or dropped. Uses the Browse API
        only: the browser fallback shares one Chromium with the sweep."""
        w = db.want(want_id)
        if w is None:
            raise HTTPException(404, "no such want")
        if w["_owned"]:
            raise api.Problem(409, "This card is now in Owned. No searches ran.")
        if not s.ebay_api:
            raise HTTPException(503, "explain needs the eBay Browse API keys")
        return health.check_searches(db, s, w)
