"""Compare PSA 10 auctions with sales and fixed prices for the same card."""

from __future__ import annotations

import datetime as dt
import json
import math
import re
import sqlite3
from statistics import median

from . import market, match, slab, value
from .config import Settings


def sold(c: sqlite3.Connection, w: dict, star: str, today: dt.date) -> list[dict]:
    rows = c.execute(
        """SELECT item_id, date, usd FROM sold WHERE want_id=? AND kind='psa' AND star=?
           AND date BETWEEN ? AND ? ORDER BY date DESC, item_id DESC""",
        (match.comp_id(w), star, (today - dt.timedelta(days=89)).isoformat(), today.isoformat()),
    )
    seen = {r[0] for r in c.execute("SELECT item_id FROM blocked")}
    sales = []
    for row in rows:
        item = match.ebay_id(row["item_id"])
        key = item or row["item_id"]
        if key in seen or not market.day(row["date"]) or not market.amount(row["usd"]):
            continue
        seen.add(key)
        sales.append({"item_id": item, "date": row["date"], "price": row["usd"]})
    return sales


def offers(c: sqlite3.Connection, w: dict, star: str, now: dt.datetime) -> list[dict]:
    """Show unknown delivery separately. Only a known delivered total can lower the limit."""
    # Sweep timestamps are local ISO strings, to seconds for last_seen and minutes for ends.
    rows = c.execute(
        """SELECT item_id, title, usd, ship, art, slab FROM feed_listings l
           WHERE want_id=? AND kind='psa' AND star=? AND active AND NOT auction
           AND NOT changed_photo AND cur='USD' AND last_seen >= ? AND (ends IS NULL OR ends > ?)
           AND NOT EXISTS (SELECT 1 FROM blocked b WHERE b.item_id=l.item_id)
           AND NOT EXISTS (SELECT 1 FROM outcomes o WHERE o.item_id=l.item_id AND status IN ('sold','unsold'))
           ORDER BY ship IS NULL, usd+ship, usd, item_id""",
        (w["_id"], star, (now - dt.timedelta(days=1)).isoformat(), now.isoformat()),
    )
    result = []
    for row in rows:
        title, ship = row["title"], row["ship"]
        if (
            not re.fullmatch(r"[0-9]{9,15}", row["item_id"])
            or not market.amount(row["usd"])
            or (ship is not None and ship != 0 and not market.amount(ship))
        ):
            continue
        art = json.loads(row["art"] or "{}")
        label = json.loads(row["slab"] or "{}")
        if (
            not match.keep(w, "psa", title, title)
            or match.bucket(w, "psa", title) != star
            or art.get("verdict") in ("differs", "unwanted")
            or label.get("hold")
            or slab.wrong({"sure": False} | label, w, star)
        ):
            continue
        result.append(
            {
                "item_id": row["item_id"],
                "title": title,
                "price": row["usd"],
                "delivery": ship,
                "delivered": round(row["usd"] + ship, 2) if ship is not None else None,
            }
        )
    return result


def read(c: sqlite3.Connection, s: Settings, w: dict, star: str, defaults: dict) -> dict:
    """One pricing rule for the sweep, review, reservation and final submission check."""
    now = dt.datetime.now().replace(microsecond=0)
    sales = sold(c, w, star, now.date())
    cutoff = (now.date() - dt.timedelta(days=29)).isoformat()
    recent = [r for r in sales if r["date"] >= cutoff]
    days = 30 if len(recent) >= 3 else 90
    sample = recent if days == 30 else sales
    midpoint = median(r["price"] for r in sample) if sample else None
    listings = offers(c, w, star, now)
    known = [r for r in listings if r["delivered"] is not None]
    unknown = [r for r in listings if r["delivered"] is None]
    cheapest = known[0]["delivered"] if known else None
    limit, explanation = 0, ""
    if midpoint and len(sample) >= 3:
        basis, source = midpoint, f"{days}-day median"
        if cheapest is not None and cheapest < midpoint:
            basis, source = cheapest, "lowest Buy It Now with delivery"
        target = value.bid_cents(basis * s.snipes.percent / 100)
        limit = min(target, s.snipes.maximum * 100)
        card = match.ceiling(w, "psa", star, defaults)
        cap = "snipe"
        if card is not None and (not math.isfinite(card) or card <= 0):
            limit, cap = 0, "card"
        elif card is not None and card <= s.snipes.maximum:
            limit = min(limit, value.bid_cents(card))
            cap = "card" if card < s.snipes.maximum else "card and snipe"
        explanation = f"{s.snipes.percent}% of the {source} (${basis:.2f}) gives ${target/100:.2f}."
        if limit < target:
            explanation += f" The {cap} limit caps that at ${limit/100:.2f}."
        explanation += (
            " We subtract delivery, leave about 3% room to raise the bid when possible"
            " and skip common bid endings."
        )
    return {
        "days": days,
        "median": midpoint,
        "sales": len(sample),
        "recent": sample[:5],
        "offers": known[:3] + unknown[:2],
        "offer_count": len(listings),
        "cheapest": cheapest,
        "explanation": explanation,
        "limit": limit,
        # Older clients always label the original two fields as 90-day figures.
        "median_90": median(r["price"] for r in sales) if sales else None,
        "sales_90": len(sales),
    }
