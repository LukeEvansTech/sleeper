"""Search rows as the listings and sales of a want, each read on its own."""

from __future__ import annotations

import logging
from typing import Callable

from . import match, value

log = logging.getLogger(__name__)


def sale(w: dict, kind: str, today: str, r: dict) -> dict | None:
    """One sold row as a sale of this want, or None when it is not one."""
    if not match.keep(w, kind, r["title"], r["text"]):
        return None
    usd = match.money(r["price"])
    if usd <= 0:
        return None
    return {
        "item_id": r["id"],
        "want_id": match.comp_id(w),
        "kind": kind,
        "star": match.bucket(w, kind, r["title"]),
        "usd": usd,
        "date": match.sold_date(match.card_text(r), today),
        "title": r["title"][:200],
    }


def listing(w: dict, kind: str, defaults: dict, r: dict) -> dict | None:
    """One search row as a listing of this want, or None when it is not one."""
    if not match.keep(w, kind, r["title"], r["text"]):
        return None
    # never the print's own: 1★ and 2★ share their art
    star = match.bucket(w, kind, r["title"])
    usd = match.money(r["price"])
    if usd <= 0:  # price element missing or unparsed: never a $0 deal
        return None
    ship, bids, left, span = match.terms(r)
    f = {
        "item_id": r["id"],
        "kind": kind,
        "want_id": w["_id"],
        "title": r["title"][:200],
        "usd": usd,
        "ship": ship,
        "star": star,
        "auction": int(bool(bids)),
        "bids": bids,
        "time_left": left,
        "ends": r.get("ends")
        or ((r["seen"] + span).isoformat(timespec="minutes") if span is not None else None),
        "obo": int("or Best Offer" in r["text"]),
        **{k: r.get(k, "") for k in ("img", "cur", "gallery")},
        "cap": match.ceiling(w, kind, star, defaults),
    }
    f["deal"] = value.wanted(f, value.under(w))
    return f


def read(
    rows: list[dict], blocked: set[str], make: Callable[[dict], dict | None]
) -> tuple[list[dict], int]:
    """(what ``make`` made of the rows, how many it could not read). Each of those is logged by its
    item ID and skipped; the others count as usual."""
    out, skipped = [], 0
    for r in rows:
        if r["id"] in blocked:
            continue
        try:
            got = make(r)
        except (ValueError, OverflowError) as e:
            log.warning("listing %s skipped: not readable (%s)", r["id"], type(e).__name__)
            skipped += 1
            continue
        if got:
            out.append(got)
    return out, skipped
