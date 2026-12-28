"""Is a listing good value, and is it cheaper to buy a raw copy and grade it?

Everything here is pure: it takes the listing, the want, sold comps and PSA pop, and returns the
verdict the deal page and the alert show.
"""

from __future__ import annotations

import datetime as dt
import math
import re
import statistics
from collections.abc import Mapping
from dataclasses import dataclass, field

from . import match

UA_POP_TAG = {"FMA": "fma", "EVA": "eva", "CSM": "csm", "AOT": "aot"}


@dataclass
class Comp:
    median: float
    count: int
    last: str
    low: float
    high: float


def comps(sold: list[dict], today: dt.date, days: int = 90) -> dict[tuple[int, str, str], Comp]:
    """(want_id, kind, star) -> sold-price summary over the last `days` days."""
    cut = (today - dt.timedelta(days=days)).isoformat()
    by: dict[tuple[int, str, str], list[tuple[float, str]]] = {}
    for x in sold:
        if x["date"] >= cut and x["usd"] > 0:
            by.setdefault((x["want_id"], x["kind"], x["star"]), []).append((x["usd"], x["date"]))
    return {
        k: Comp(
            median=statistics.median(p for p, _ in v),
            count=len(v),
            last=max(d for _, d in v),
            low=min(p for p, _ in v),
            high=max(p for p, _ in v),
        )
        for k, v in by.items()
    }


def star_of(desc: str) -> str:
    m = re.search(r"(\d) star", desc.lower())
    return m.group(1) if m else "-"


def pop_for(pop: list[dict], w: dict) -> list[dict]:
    """PSA pop rows for one want: its pop term and row regex, else every name word in its set."""
    if w.get("pop"):
        term, row = w["pop"].get("term"), w["pop"].get("row", "")
        hits = [p for p in pop if p.get("term") == term and re.search(row, p["descr"], re.I)]
        return sorted(hits, key=lambda p: -p["total"])
    tag = UA_POP_TAG.get(w.get("set", ""))
    if not tag:
        return []
    words = (w.get("match") or w["who"]).lower().split()
    hits = []
    for p in pop:
        d, s = p["descr"].lower(), p["set_name"].lower()
        if ("mari makinami" in d and "mari" not in words) or (tag not in s and "promo" not in s):
            continue
        if all(re.search(rf"(?<![a-z0-9]){re.escape(x)}(?![a-z0-9])", d) for x in words):
            hits.append(p)
    return sorted(hits, key=lambda p: -p["total"])


def card_pop(w: dict, star: str, pop_rows: list[dict]) -> tuple[int, int]:
    """(PSA 10s, total graded) for this card: its pop rows, else psa_pop on the want when that has more."""
    rows = [p for p in pop_rows if star_of(p["descr"]) == star]
    gems, total = sum(p["gems"] for p in rows), sum(p["total"] for p in rows)
    typed = w.get("psa_pop") or {}
    if int(typed.get("total") or 0) > total:
        gems, total = int(typed.get("gems") or 0), int(typed["total"])
    return gems, total


def gem_rate(w: dict, star: str, pop_rows: list[dict], set_rates: dict) -> tuple[float | None, str]:
    """Chance a raw copy grades PSA 10: the card's own pop when 10+ have been graded, else the set's."""
    gems, total = card_pop(w, star, pop_rows)
    if total >= 10:
        return gems / total, f"this card's PSA pop ({gems}/{total})"
    rate = set_rates.get(w.get("set", ""))
    if rate:
        return float(rate), f"the {w['set']} set average"
    return None, ""


def pop_line(w: dict, pop_rows: list[dict], set_rates: dict) -> str:
    """One sentence for the top of the page for one want: its PSA pop and gem rate, per star when it has several."""
    stars = sorted({star_of(p["descr"]) for p in pop_rows}) or ["-"]
    parts = []
    for star in stars:
        gems, total = card_pop(w, star, pop_rows)
        if not total:
            continue
        label = ("No star: " if star == "-" else f"{star} star: ") if len(stars) > 1 else ""
        text = f"{label}PSA pop {gems}/{total}, {gems / total:.0%} gem rate"
        if total < 10:  # gem_rate needs 10 graded before it trusts the card's own pop
            rate, src = gem_rate(w, star, pop_rows, set_rates)
            text += (
                f" (under 10 graded, so prices use {src})"
                if rate
                else " (too few graded to price on)"
            )
        parts.append(text)
    if parts:
        return "; ".join(parts) + "."
    rate = set_rates.get(w.get("set", ""))
    if rate:
        return f"No PSA pop for this card; the {w['set']} set gem rate is {float(rate):.0%}."
    return "No PSA pop or gem rate for this card yet."


UNDER = 50.0  # a PSA 10 for less costs about what grading a raw copy does (owner, 2026-12-15)


ASLEEP = 60.0  # and of a paused want, which is told of nothing else (owner, 2026-12-26)


def under(w: Mapping) -> float:
    """The price a PSA 10 of this want is a bargain below."""
    return UNDER if w.get("_enabled", True) else ASLEEP


def bargain(r: Mapping, limit: float = UNDER) -> bool:
    """A PSA 10 to buy now for under $50 with delivery. An auction's bid so far is not its price."""
    ten = r["kind"] == "psa" and not r["star"].startswith("g")
    return ten and not r["auction"] and 0 < r["usd"] + (r["ship"] or 0) < limit


def wanted(r: Mapping, limit: float = UNDER) -> int:
    """Is a listing's price one to rate: under its ceiling, or a bargain whatever the ceiling?"""
    return int(
        bargain(r, limit) or (r["cap"] is not None and r["usd"] + (r["ship"] or 0) <= r["cap"])
    )


@dataclass
class Verdict:
    rating: str  # great | good | fair | high | unknown
    headline: str
    advice: str
    reasons: list[str] = field(default_factory=list)
    total: float = 0.0
    grade_cost: float | None = None
    max_bid: float | None = None  # the limit in whole dollars; the Gixen amount is `snipe`
    snipe: float | None = None
    limit_why: str = ""
    expected: float | None = None  # estimated winning bid before delivery, when there are comps
    held: bool = False  # a running auction is never a deal on its bid so far, nor past its limit
    buy_to_grade: bool = False
    median: float | None = None  # same kind and star bucket, 90 days
    low: float | None = None
    high: float | None = None
    # a running auction that usually sells within the ceiling and can still be bid on
    snipeable: bool = False
    limit: float | None = None  # an auction's item-price limit before snipe_bid's odd cents
    gem: float | None = None  # chance a raw copy grades PSA 10
    gem_own: bool = False  # gem comes from this card's own pop, not the set average
    pop: tuple[int, int] | None = None  # (PSA 10s, total graded) for this card

    bargain: bool = False  # a PSA 10 under $50: a deal whatever the ceiling and recent sales say
    alert_rating: str = ""  # rank individual alerts by likely cost, even on a low opening bid

    @property
    def steal(self) -> bool:
        """At 40% of market or less, and not a running auction judged on its opening bid."""
        return self.expected is None and self.market is not None and self.market <= 0.4

    @property
    def gem_band(self) -> str:
        """low under 20%, mid under 40%, high from 40%; "" with no rate."""
        if self.gem is None:
            return ""
        return "low" if self.gem < 0.2 else "mid" if self.gem < 0.4 else "high"

    @property
    def market(self) -> float | None:
        """Landed price as a share of the sold median (1.0 = market price)."""
        return self.total / self.median if self.median else None

    @property
    def is_deal(self) -> bool:
        """Under the ceiling is not enough: the price must also beat recent sales, or grading must pay."""
        if self.held:
            return False
        if self.snipeable or self.bargain or self.buy_to_grade:
            return True
        # A low current bid alone cannot qualify an auction with a known market price.
        return self.expected is None and self.rating in ("great", "good", "unknown")


# eBay US bid increments: (current bid at or above, increment), in cents.
INCREMENTS = [
    (0, 5),
    (100, 25),
    (500, 50),
    (2500, 100),
    (10000, 250),
    (25000, 500),
    (50000, 1000),
    (100000, 2500),
    (250000, 5000),
    (500000, 10000),
]
FINAL_WINDOW_H = 6.0  # the default sweep interval: seen once in this window, it is rated on its bid


def increment(current: float) -> float:
    """The smallest rise eBay accepts over this current bid (US table, USD)."""
    cents = round(current * 100)
    step = [inc for floor, inc in INCREMENTS if cents >= floor][-1]
    return step / 100


def bid_cents(limit: float) -> int:
    """Round down a dollar limit, ignoring floating point noise at whole cents."""
    return math.floor(round(limit * 100, 6))


def minimum_bid(current: float, bids: int) -> int:
    """Next acceptable bid in cents. The opening price needs no increment."""
    return max(1, round(current * 100) + (round(increment(current) * 100) if bids else 0))


# Shared with the bid editor. Exact amounts entered by hand never use this filter.
COMMON_ENDINGS = (*range(0, 100, 5), 1, 99)


def snipe_bid(limit: float, current: float | None = None, bids: int = 1) -> float | None:
    """The amount to enter in Gixen: just under the limit, avoiding the round amounts other bidders use.

    Steps down from the limit a cent at a time until the cents are not a multiple of 5 and not
    .01 or .99. None when the limit is below the next minimum bid (current bid plus one increment,
    or the opening price itself while there are no bids), or when nothing positive is left."""
    if not math.isfinite(limit) or limit <= 0:
        return None
    cents = bid_cents(limit)
    while cents > 0 and cents % 100 in COMMON_ENDINGS:
        cents -= 1
    if cents <= 0:
        return None
    if current is not None and cents < minimum_bid(current, bids):
        return None
    return cents / 100


def review_bid(limit: float, current: float, bids: int) -> float | None:
    """Leave about three 1% taps below the limit if the auction still allows it."""
    # Once the minimum overtakes that suggestion, use a stable upper bid. Tracking
    # each price rise here would invalidate tickets and send repeated alerts.
    return snipe_bid(limit / 1.03, current, bids) or snipe_bid(limit, current, bids)


def hours_left(listing: dict, now: dt.datetime | None = None) -> float | None:
    """Hours until an auction ends (negative once it has), None when its end is not known."""
    try:
        at = dt.datetime.fromisoformat(listing["ends"])
    except (KeyError, TypeError, ValueError):
        return None
    return (at - (now or dt.datetime.now())).total_seconds() / 3600


def _bid_count(listing: dict) -> int:
    m = re.search(r"\d+", listing.get("bids") or "")
    return int(m.group(0)) if m else 0


def _pct(a: float, b: float) -> str:
    return f"{a / b:.0%}"


def _market_rating(total: float, median: float) -> str:
    ratio = total / median
    if ratio <= 0.75:
        return "great"
    if ratio <= 0.92:
        return "good"
    if ratio <= 1.08:
        return "fair"
    return "high"


FAIR_SALES = 3  # sales a median needs before an auction over the max bid is called fair


def fair_auction(total: float, comp: Comp, cheapest: float) -> bool:
    """Is an auction's next bid a fair price: under the sold median, and at least 15% under the
    cheapest copy to buy now? One far below the median is no price yet: it will be bid up."""
    return (
        comp.count >= FAIR_SALES
        and total < comp.median
        and _market_rating(total, comp.median) != "great"
        and total <= cheapest * 0.85
    )


def _auction_outlook(usd: float, ship: float | None, median: float) -> str:
    if usd >= median:
        where = "at" if usd == median else "above"
        return f"The bid is already {where} the ${median:,.0f} sold median"
    total = usd + (ship or 0)
    current = f"${total:,.2f} delivered" if ship is not None else f"${usd:,.2f} bid"
    discount = round(100 * (1 - total / median))
    if discount:
        current += f" ({abs(discount)}% {'below' if discount > 0 else 'above'} market)"
    return f"Now {current}. Expected finish ${median:,.0f} before delivery (sold median)"


def landed(listing: dict) -> float:
    """The listing amount with known delivery, before any grading or auction estimate."""
    return float(listing["usd"]) + (listing.get("ship") or 0)


def assess(
    listing: dict,
    w: dict,
    cmp: dict,
    pop_rows: list[dict],
    set_rates: dict,
    fee: float,
    grade_ship: float,
    now: dt.datetime | None = None,
) -> Verdict:
    kind, star, usd = listing["kind"], listing["star"], float(listing["usd"])
    shop = (
        listing["title"].partition(" · ")[0] if listing.get("item_id", "").startswith("ct") else ""
    )
    ship = listing.get("ship")
    total = landed(listing)
    cap = listing.get("cap")
    left = hours_left(listing, now) if listing.get("auction") else None
    running = bool(listing.get("auction")) and (left is None or left > 0)
    wid = int(w.get("family") or w["_id"])  # split prints share their card's comps
    ten, raw = cmp.get((wid, "psa", star)), cmp.get((wid, "raw", star))
    rate, rate_src = gem_rate(w, star, pop_rows, set_rates)
    pop_gems, pop_total = card_pop(w, star, pop_rows)
    reasons: list[str] = []
    ship_txt = (
        "free delivery" if ship == 0 else f"${ship:,.2f} delivery" if ship else "delivery not shown"
    )
    if not shop:
        reasons.append(f"${usd:,.2f} + {ship_txt} = ${total:,.2f} landed at the Oregon address")

    if cap is not None:
        if total <= cap:
            reasons.append(f"Under your ceiling of ${cap:,.0f} by ${cap - total:,.0f}")
        else:
            reasons.append(f"Over your ceiling of ${cap:,.0f} by ${total - cap:,.0f}")

    same = ten if kind == "psa" else raw
    label = match.label(kind, star)
    # Sold prices exclude delivery. Keep it in the cost for ceilings and grading.
    expected = max(usd, same.median) if running and same else None
    expected_total = expected + (ship or 0) if expected is not None else total
    if same:
        rating = _market_rating(total, same.median)
        reasons.append(
            f"{_pct(total, same.median)} of the {label} sold median ${same.median:,.0f} "
            f"({same.count} sale{'s' * (same.count != 1)} in 90 days, ${same.low:,.0f}-${same.high:,.0f}, "
            f"last {same.last})"
        )
        if running and usd < same.median and ship:
            reasons.append(
                f"At the sold median, this auction would cost ${expected_total:,.2f} with delivery"
            )
    else:
        rating = "unknown" if cap is None or total > cap else "good"
        reasons.append(f"No {label} sales of this card recorded in the last 90 days")

    grade_cost = None
    buy_to_grade = False
    if rate and not shop:
        base, what = (expected_total, "this copy") if kind == "raw" else (None, "")
        if kind != "raw" and raw:
            base, what = raw.median, f"a raw copy at the ${raw.median:,.0f} median"
        if base is not None:
            grade_cost = (base + fee + grade_ship) / rate
            reasons.append(
                f"Grading {what}: ${base:,.0f} + ${fee:.2f} PSA Value + ${grade_ship:.0f} shipping, "
                f"÷ {rate:.0%} gem rate ({rate_src}) = ${grade_cost:,.0f} per PSA 10"
            )

    held = False
    if running:
        if not same:  # no comps: the finish is unknowable, so only the last hour counts
            held = left is None or left > FINAL_WINDOW_H
            if held:
                rating = "unknown"
        elif cap is not None and expected_total > cap:
            held = True  # even the likely finish is over the ceiling

    if kind == "psa":
        if grade_cost and grade_cost < total * 0.8:
            advice = (
                f"Buying raw and grading is cheaper (~${grade_cost:,.0f} per 10 against ${total:,.0f}), "
                "but takes weeks and the gem rate is a gamble."
            )
        elif rating in ("great", "good") and ten:
            advice = f"Buy the slab: the price is below what {label}s have been selling for."
        elif rating == "good":
            advice = f"Under your ceiling, but there are no {label} sales to compare it with."
        elif rating == "fair":
            advice = "Fair market price. Buy if you want it now; otherwise offer below the median."
        elif rating == "high":
            advice = f"Pass or offer: priced above recent {label} sales."
        else:
            advice = "No sales history yet: judge it on your ceiling alone."
    else:
        if grade_cost and ten:
            if grade_cost < ten.median * 0.85:
                buy_to_grade = True
                advice = f"Buy to grade: ~${grade_cost:,.0f} per PSA 10 against a ${ten.median:,.0f} slab median."
            else:
                advice = (
                    f"Grading this costs ~${grade_cost:,.0f} per 10, close to the ${ten.median:,.0f} "
                    "slab median: buy the slab instead unless you want the raw."
                )
        elif rating in ("great", "good") and ten:
            advice = (
                f"Good raw price. No gem rate for {w.get('set', 'this set')} yet, so the cost of "
                f"grading it cannot be set against the ${ten.median:,.0f} slab median."
            )
        elif rating in ("great", "good"):
            advice = "Good raw price. No PSA 10 sales yet to compare a graded copy against."
        else:
            advice = "Judge on the photos and your ceiling; there is little sales history."

    max_bid = snipe = limit = None
    limit_why = ""
    capped = True  # the ceiling, not the market, sets the max bid
    if listing.get("auction"):
        # Keep the bid inside what still counts as a deal (Verdict.is_deal): "good" or better against
        # the same kind's sold median, or for a raw copy, grading under 85% of the PSA 10 median.
        anchors: list[tuple[float, str]] = []
        if cap:
            anchors.append((cap, f"your ceiling of ${cap:,.0f}"))
        # Value limits: a slab's own median; a raw copy's grading value, else its raw median.
        if kind == "psa" and ten:
            anchors.append(
                (ten.median * 0.92, f"92% of the {label} sold median ${ten.median:,.0f}")
            )
        if kind == "raw":
            # Either route keeps a raw copy a deal, so the more generous one sets the limit.
            routes: list[tuple[float, str]] = []
            if ten and rate:
                routes.append(
                    (
                        ten.median * 0.84 * rate - fee - grade_ship,
                        f"what still beats grading (PSA 10 median ${ten.median:,.0f})",
                    )
                )
            if raw:
                routes.append((raw.median * 0.92, f"92% of the raw sold median ${raw.median:,.0f}"))
            routes = [x for x in routes if math.isfinite(x[0])]
            if routes:
                anchors.append(max(routes))
        anchors = [x for x in anchors if math.isfinite(x[0])]
        if anchors:
            low, why = min(anchors)
            # a ceiling tied with the market's limit does not lower the bid
            capped = (
                why.startswith("your ceiling")
                and sum(round(x, 2) == round(low, 2) for x, _ in anchors) == 1
            )
            limit = low - (ship or 0)
            max_bid = float(max(0, math.floor(limit)))  # never round up
            snipe = snipe_bid(limit, usd, _bid_count(listing))
            limit_why = f"The lower of {why}" + (f", less ${ship:,.2f} delivery" if ship else "")
            if running and same:
                finish = _auction_outlook(usd, ship, same.median)
            elif running:
                finish = "Auction: no sold median to judge the finish by"
            else:
                finish = "Auction"
            if snipe is not None:
                advice = f"{finish}; bid up to ${snipe:,.2f}." if running else advice
                if not running:
                    advice += f" Auction: max bid ${snipe:,.2f} keeps it a deal."
            else:
                held = running  # no bid can win it within the limit, however good its price looks
                max_bid = None
                limit_why += ". The limit is already below the next minimum bid"
                advice = (
                    f"{finish}; the limit is already below the next minimum bid."
                    if running
                    else advice
                )

    # A running auction is a deal when its likely finish is within the ceiling and a max bid is
    # still possible: a snipe at that bid wins it under the market or loses it for nothing.
    # Over the ceiling at the likely finish is still worth a snipe when the ceiling does not lower
    # the max bid, or that bid reaches the lowest recent sale: losing costs nothing.
    if held and same and snipe is not None and limit is not None:
        held = capped and snipe < same.low
    snipeable = running and same is not None and snipe is not None and not held

    cheap = bargain({**listing, "ship": ship, "auction": listing.get("auction")}, under(w))
    if cheap:
        reasons.append(f"A PSA 10 under ${under(w):,.0f}: about what grading a raw copy costs")
        if rating not in ("great", "good"):
            advice = f"Buy the slab: under ${under(w):,.0f}, about what grading a raw copy costs."

    star_txt = f"{match.star_label(star)} ".lstrip()
    headline = f"{w['who']} {star_txt}{label} ${total:,.0f}"
    if shop:
        headline = f"{shop} · {w['who']} {star_txt}{label} ${usd:,.2f} before delivery and fees"
        advice = f"{listing['title']}. Check the condition, delivery and fees on CardTrader."
        if listing.get("cur") == "GBP":
            advice += " Converted from GBP."
        if kind == "psa":
            advice += " The seller supplied the grade."
    return Verdict(
        rating,
        headline,
        advice,
        reasons,
        total,
        grade_cost,
        max_bid,
        snipe,
        limit_why,
        expected,
        held,
        buy_to_grade,
        median=same.median if same else None,
        low=same.low if same else None,
        high=same.high if same else None,
        snipeable=snipeable,
        limit=limit,
        gem=rate,
        gem_own=pop_total >= 10,
        pop=(pop_gems, pop_total) if pop_total else None,
        bargain=cheap,
        alert_rating=_market_rating(expected_total, same.median) if running and same else rating,
    )
