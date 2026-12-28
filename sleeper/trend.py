"""The price trend on the listings page of a want: its sold prices over time, one chart per kind and
star bucket, as the valuation compares them, so a PSA 10 and a raw copy never share a line."""

from __future__ import annotations

import datetime as dt
from typing import Any

from fieldkit import chart

from . import match
from .db import DB

DAYS = 30  # the trend sentence compares the last 30 days with the 30 before
SMOOTH = 5  # the line is the median of each sale and the 4 before it
SHOWN = "coalesce(json_extract(art, '$.verdict'), '') != 'differs'"
TITLE = "Price trend"  # each panel's heading, on the page and the phone
EMPTY = "Not enough sales yet to show a trend."
FIGURES = "Show the figures"  # the fold under each chart holding its sales as a table


def _name(kind: str, star: str) -> str:
    grade = match.label(kind, star).replace("raw", "Raw")
    return f"{match.star_label(star)} {grade}".lstrip()


def sold_url(item_id: str) -> str:
    """The sale's own eBay page: without these, eBay sends an old one to a page of similar items."""
    item = match.ebay_id(item_id)
    return f"https://www.ebay.com/itm/{item}?nordt=true&orig_cvip=true" if item else ""


def ref_label(low: float) -> str:
    return f"Cheapest listed now {chart.amount(low, '$')}"


def panels(db: DB, w: dict, kind: str = "", now: dt.date | None = None) -> list[dict[str, Any]]:
    """One panel per (kind, star) the want has sales in, PSA 10 first; ``kind`` keeps only that one.

    ``sold`` is the one record of sales: the sold search's rows, sales pushed from a browser and
    watched auctions that ended with a bid, each once by item id, at the item price without
    postage. Each panel has a title, its trend sentence and a chart; with under two sales it has
    neither, and with no sales at all there is one such panel with no title. ``heading`` and
    ``empty_text`` are the words the page and the phone show; ``sales`` (date, usd, title, url) and
    ``low`` (cheapest listed now) are what the chart was drawn from, for the phone."""
    rows = db.all(
        "SELECT item_id, kind, star, usd, date, title FROM sold WHERE want_id = ? AND usd > 0 "
        "AND (? = '' OR kind = ?) ORDER BY kind, star, date",
        match.comp_id(w),
        kind,
        kind,
    )
    asks = {
        (r["kind"], r["star"]): r["low"]
        for r in db.all(
            f"SELECT kind, star, min(usd) AS low FROM listings WHERE active = 1 AND want_id = ? "
            f"AND NOT auction AND {SHOWN} GROUP BY kind, star",
            w["_id"],
        )
    }
    by: dict[tuple[str, str], list[tuple[str, float, str, str]]] = {}
    for r in rows:
        by.setdefault((r["kind"], r["star"]), []).append(
            (r["date"], r["usd"], r["title"], sold_url(r["item_id"]))
        )
    out = []
    for (k, star), pts in sorted(by.items(), key=lambda kv: (kv[0][0] != "psa", kv[0][1])):
        said = chart.trend(pts, days=DAYS, now=now, money="$")
        drawn = None
        if len(pts) >= 2:
            low = asks.get((k, star))
            drawn = chart.line(
                [
                    {
                        "name": f"Median of the last {SMOOTH} sales",
                        "points": chart.rolling_median(pts, SMOOTH),
                        "draw": "line",
                        "table": False,
                    },
                    {"name": "Sales", "points": pts},
                ],
                money="$",
                refs=[(low, ref_label(low))] if low else [],
            )
        out.append(
            {
                "title": _name(k, star),
                "text": said["text"] if drawn else "",
                "chart": drawn,
                "sales": pts,
                "low": asks.get((k, star)),
            }
        )
    return [
        p
        | {
            "heading": f"{TITLE}: {p['title']}" if p["title"] else TITLE,
            "empty_text": EMPTY,
            "figures_label": FIGURES,
        }
        for p in out or [{"title": "", "text": "", "chart": None, "sales": [], "low": None}]
    ]
