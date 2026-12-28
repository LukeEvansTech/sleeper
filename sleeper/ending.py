"""PSA auctions at a fair price that end soon: PSA 10s, and lower grades of a want that takes them,
each against its own grade. They are over the ceiling or the max bid, so they are
no deal and no bid is proposed, but copies usually sell for more and cost more to buy now."""

import datetime as dt

from fieldkit import notify

from . import match, snipe_market, snipes, value
from .db import DB

HOURS = 8.0  # longer than the widest gap between sweeps, so one falls in it with time left to bid


def auctions(db: DB, run_id: int, wants: dict[int, dict], cmp: dict) -> list[dict]:
    """The auctions of this sweep to tell of, soonest end first, before their photo and label count.
    One already told of as a deal, or proposed as a snipe, is not told again. A ceiling of zero rules
    a card out."""
    now = dt.datetime.now().replace(microsecond=0)
    out = []
    for row in db.all(
        """SELECT * FROM feed_listings l
           WHERE last_run = ? AND active AND auction AND kind = 'psa' AND NOT deal
           AND NOT changed_photo AND coalesce(cap, 1) > 0
           AND NOT EXISTS (SELECT 1 FROM alerts a WHERE a.item_id = l.item_id AND a.kind = l.kind)
           AND NOT EXISTS (SELECT 1 FROM snipes s WHERE s.item_id = l.item_id)
           AND NOT EXISTS (SELECT 1 FROM blocked b WHERE b.item_id = l.item_id)
           ORDER BY ends, item_id""",
        run_id,
    ):
        r = dict(row)
        w, left = wants.get(r["want_id"]), value.hours_left(r, now)
        if not w or not w.get("_enabled", True) or left is None or not 0 < left <= HOURS:
            continue
        comp = cmp.get((match.comp_id(w), "psa", r["star"]))
        with db.tx() as c:
            offers = snipe_market.offers(c, w, r["star"], now, unstated=True)
        if not comp or not offers:
            continue
        # Delivery that is not shown counts as nothing on either side.
        r["next"] = snipes.next_bid(r) / 100
        r["total"] = r["next"] + (r["ship"] or 0)
        r["cheapest"] = min(o["delivered"] or o["price"] for o in offers)
        r["comp"] = comp
        if value.fair_auction(r["total"], comp, r["cheapest"]):
            out.append(r)
    return out


def words(r: dict, w: dict) -> tuple[str, str, str]:
    """The alert about one: title, body and button."""
    name = " ".join(
        x for x in (w["who"], match.star_label(r["star"]), match.label("psa", r["star"])) if x
    )
    comp, cap = r["comp"], r["cap"]
    delivery = (
        f"${r['total']:,.2f} with delivery" if r["ship"] is not None else "delivery not shown"
    )
    over = r["total"] - cap if cap is not None else 0
    facts = [
        delivery,
        f"below the ${comp.median:,.0f} sold median ({comp.count} sales in 90 days)",
        f"{1 - r['total'] / r['cheapest']:.0%} under the cheapest Buy It Now (${r['cheapest']:,.2f})",
        f"over your ceiling of ${cap:,.0f} by ${over:,.2f}" if over > 0 else "",
        f"auction {r['bids']} {r['time_left']}",
    ]
    return notify.compose("FAIR PRICE", f"{name}, next bid ${r['next']:,.2f}", facts, "deal")
