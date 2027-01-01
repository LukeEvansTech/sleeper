"""The figures at the top of Reports, which the phone reads from /api/v1/reports: sets completed,
how prices move in each set, what the owned cards are worth against what was paid, grades, snipes
and deals. Each function here is one section's query and ``build`` puts them in order."""

from __future__ import annotations

import datetime as dt
import math
import statistics
from collections import Counter
from typing import Any

from fastapi import FastAPI
from fieldkit import chart, pages, reports

from . import checklists, grading, grading_web, match, owned
from . import report_sources as sources
from .db import DB
from .trend import SHOWN

SPAN, SPANS = 30, 12  # a dot of the price trend is 30 days of sales, and a chart a year of them
CARD_SALES = 5  # a card's usual price is the median of at least this many sales in that year
DOT_SALES = 10  # fewer sales in the 30 days leave the dot out
DOTS = 4  # fewer dots than this is no trend to draw
CHARTS = 6
KINDS = {"psa": "PSA 10", "raw": "raw"}
ROWS = 5  # the highest gains listed, and the lowest


def _share(part: float, whole: float) -> int:
    return round(100 * part / whole) if whole else 0


def _sets(db: DB) -> list[tuple[str, int, int]]:
    """(title, cards held, cards) of every sub-set with a checklist, as Wanted counts them."""
    have, _ = grading_web.held(db, [])
    return checklists.progress(db.wants(), have, db.owned(), checklists.loose(db))


def completion(sets: list[tuple[str, int, int]]) -> dict[str, Any]:
    """The share held of each sub-set with a card held, the fullest first."""
    rows = [
        (title, _share(n, of), f"{n} of {of} ({_share(n, of)}%)", "ok" if n == of else "")
        for title, n, of in sets
        if n
    ]
    names = list(dict.fromkeys(sub["franchise"] for sub in checklists.load()))
    note = (
        f"Each set with a checklist and a card held. The {len(sets)} checklists are the "
        f"special printings of {' and '.join(names)}. Other sets have none."
    )
    return reports.bars(
        "Set completion",
        sorted(rows, key=lambda r: (-r[1], r[0])),
        of=100,
        note=note if rows else "",
        empty="No set with a checklist has a card held yet.",
    )


def _levels(db: DB, today: dt.date) -> dict[tuple[str, str], dict[int, list[float]]]:
    """For each set and kind, by how many 30-day spans ago: every sale of the last year as a
    percent of its own card's median price in that year. A plain median rises when a dearer card
    happens to sell; this does not. A lower PSA grade is its own market, so it is left out, as is
    a sale of a listing that was blocked."""
    names: dict[int, str] = {}
    for w in db.wants():  # a split print's sales are kept under its family
        names[w["_id"]] = names[match.comp_id(w)] = w.get("set") or ""
    sales: dict[tuple[int, str, str], list[tuple[float, int]]] = {}
    for r in db.all(
        "SELECT want_id, kind, star, usd, "
        "CAST(julianday(?) - julianday(date) AS INTEGER) / ? AS age FROM sold "
        "WHERE usd > 0 AND date <= ? AND julianday(date) > julianday(?) - ? "
        "AND star NOT LIKE 'g%' AND item_id NOT IN (SELECT item_id FROM blocked)",
        today.isoformat(),
        SPAN,
        today.isoformat(),
        today.isoformat(),
        SPAN * SPANS,
    ):
        if math.isfinite(r["usd"]):  # an import can carry 1e999
            sales.setdefault((r["want_id"], r["kind"], r["star"]), []).append((r["usd"], r["age"]))
    levels: dict[tuple[str, str], dict[int, list[float]]] = {}
    for (want_id, kind, _), sold in sales.items():
        if kind not in KINDS or not names.get(want_id) or len(sold) < CARD_SALES:
            continue
        usual = statistics.median(usd for usd, _ in sold)
        spans = levels.setdefault((names[want_id], kind), {})
        for usd, age in sold:
            spans.setdefault(age, []).append(100 * usd / usual)
    return levels


def price_trend(db: DB, today: dt.date) -> dict[str, Any]:
    """Prices over a year, one chart for each set and kind with enough sales, the busiest first."""
    charts = []
    for (name, kind), spans in _levels(db, today).items():
        points = [
            (
                today - dt.timedelta(days=SPAN * age),
                round(statistics.median(level)),
                f"{len(level):,} sales in the {SPAN} days to then",
            )
            for age, level in sorted(spans.items(), reverse=True)
            if len(level) >= DOT_SALES
        ]
        if len(points) >= DOTS:
            counted = sum(len(level) for level in spans.values() if len(level) >= DOT_SALES)
            charts.append((-counted, f"{name} {KINDS[kind]}", points))
    note = (
        f"PSA 10 and raw sales have a chart each, and only the {CHARTS} with the most sales are "
        "shown. Each sale counts as a percent of its own card's median price over the last "
        f"{SPAN * SPANS} days, so 100 is a card's usual price and a dearer card selling does not "
        f"lift the line. A dot is the median of {SPAN} days of sales, {DOT_SALES} or more. Cards "
        f"with fewer than {CARD_SALES} sales and lower PSA grades are left out."
    )
    return reports.trend(
        "Price trend by set",
        {title: points for _, title, points in sorted(charts)[:CHARTS]},
        days=3 * SPAN,
        now=today,
        what="Median price level",
        noun="month of sales",
        plural="months of sales",
        note=note if charts else "",
        empty="Not enough sales yet to show a trend.",
    )


def _holdings(db: DB) -> list[dict[str, Any]]:
    """Each owned card with what all its copies are worth, as the Owned page values them."""
    mine = db.owned()
    out = []
    for w in db.wants():
        if own := mine.get(w["_id"]):
            value = owned.worth(db, w, own)
            known = value and math.isfinite(value["usd"])
            worth = value["usd"] * owned.copies(own["grade"]) if known else None
            out.append(own | {"name": w.get("who") or "", "worth": worth})
    return out


def _signed(usd: float) -> str:
    return ("+" if usd > 0 else "") + chart.amount(usd, "$")


def _gains(cards: list[dict[str, Any]]) -> list[tuple[str, float, float]]:
    """(card, paid, worth) where both are in dollars: other currencies are not compared."""
    return [
        (c["name"], c["paid_minor"] / 100, c["worth"])
        for c in cards
        if c.get("paid_minor") is not None and c.get("paid_currency") == "USD" and c["worth"]
    ]


def paid_against_worth(cards: list[dict[str, Any]]) -> dict[str, Any]:
    """The owned cards that gained the most and the least against what was paid for them."""
    gains = sorted(_gains(cards), key=lambda g: g[1] - g[2])
    other = sum(c.get("paid_minor") is not None and c.get("paid_currency") != "USD" for c in cards)
    cut = len(gains) > 2 * ROWS
    note = f"Covers {len(gains)} of {len(cards)} owned cards, those with a price paid in dollars "
    note += "and a worth. "
    if cut:
        note += f"These are the {ROWS} highest gains and the {ROWS} lowest. "
    if other:
        note += f"Left out: {pages.count(other, 'card')} paid for in another currency. "
    rows = [
        (
            name,
            chart.amount(paid, "$"),
            chart.amount(worth, "$"),
            _signed(worth - paid) + (f" ({_share(worth - paid, paid):+,}%)" if paid else ""),
        )
        for name, paid, worth in (gains[:ROWS] + gains[-ROWS:] if cut else gains)
    ]
    return reports.table(
        "Paid against worth",
        ["Card", "Paid", "Worth", "Gain"],
        rows,
        note=note + f"Worth is {owned.WORTH_NOTE}, for every copy held." if rows else "",
        empty="No owned card has a price paid in dollars and a worth yet. "
        "Enter what you paid on Owned.",
    )


def grades(db: DB) -> dict[str, Any]:
    """How my own cards came back from grading, the commonest grade first. A grade typed as a
    number takes its submission's grader, as Owned writes it."""
    rows = db.all(
        "SELECT c.grade, c.state, COALESCE(s.grader, ?) AS grader FROM grading_cards c "
        "LEFT JOIN submissions s ON s.id = c.submission_id WHERE c.owner = ? "
        "AND (c.state = ? OR c.state IN (?, ?) AND c.grade != '')",
        grading.GRADER,
        grading.ME,
        grading.IN_GRADING,
        grading.GRADED,
        grading.MOVED,
    )
    back = Counter(grading.owned_grade(r["grade"], r["grader"]) for r in rows if r["grade"])
    away = sum(r["state"] == grading.IN_GRADING for r in rows)
    note = (
        f"Your own cards that came back graded, {sum(back.values())} so far, with {away} more in "
        "grading. Other people's cards are left out."
    )
    return reports.bars(
        "Grading results",
        sorted(back.items(), key=lambda g: (-g[1], g[0])),
        note=note if back else "",
        empty="No card has come back graded yet.",
    )


def deals(db: DB) -> dict[str, Any]:
    """The eBay listings rated a deal, by the set of their want, as Deals and Ended count them."""
    rows = db.all(
        "SELECT json_extract(w.spec, '$.set') AS name, COUNT(*) AS n, SUM(l.active) AS live, "
        "date(MIN(l.first_seen)) AS first FROM feed_listings l JOIN wants w ON w.id = l.want_id "
        f"WHERE l.deal AND {SHOWN} GROUP BY name ORDER BY n DESC, name"
    )
    first = min((r["first"] for r in rows if r["first"]), default="")
    since = f" since {dt.date.fromisoformat(first):%-d %B %Y}" if first else ""
    note = (
        f"{pages.count(sum(r['n'] for r in rows), 'eBay listing', sep=True)} rated a deal"
        f"{since}, ended ones included; {sum(r['live'] or 0 for r in rows)} live now."
    )
    return reports.bars(
        "Deals found per set",
        [
            (r["name"] or "No set", r["n"], f"{r['n']}, {r['live']} live" if r["live"] else "")
            for r in rows
        ],
        note=note if rows else "",
        empty="No deal found yet.",
    )


def overview(db: DB, sets: list[tuple[str, int, int]], cards: list[dict]) -> dict[str, Any]:
    """The headline figures, a tile for each that has something behind it."""
    items: list[tuple] = []
    started = [n == of for _, n, of in sets if n]  # True for a set that is complete
    if started:
        share = f"{_share(len(started), len(sets))}% of the sets with a checklist"
        items.append(("Sets started", f"{len(started)} of {len(sets)}", share))
        done = sum(started)
        share = f"{_share(done, len(started))}% of the sets started"
        items.append(("Sets completed", f"{done} of {len(started)}", share, "ok" if done else ""))
    if priced := [c["worth"] for c in cards if c["worth"]]:
        worth = chart.amount(round(sum(priced)), "$")
        items.append(("Owned cards worth", worth, f"{len(priced)} of {len(cards)} cards priced"))
    if gains := _gains(cards):
        note = f"{len(gains)} of {len(cards)} owned cards, paid for in dollars"
        items.append(("Gain since bought", _signed(sum(g[2] - g[1] for g in gains)), note))
    cost = db.one("SELECT COUNT(cost) AS n, SUM(cost) AS usd, COUNT(*) AS every FROM submissions")
    if cost["n"]:
        note = f"cost entered for {cost['n']} of {cost['every']} submissions"
        items.append(("Grading cost", chart.amount(cost["usd"], "$"), note))
    snipes = {
        r["result"]: r["n"]
        for r in db.all("SELECT result, COUNT(*) AS n FROM snipe_results GROUP BY result")
    }
    if total := snipes.get("won", 0) + snipes.get("lost", 0):
        lost = f"{snipes.get('lost', 0)} lost"
        items.append(("Snipes won", f"{snipes.get('won', 0)} of {total}", lost))
    return reports.stats("Overview", items, empty="Nothing collected yet.")


def build(db: DB) -> list[dict[str, Any]]:
    """The sections in the order they are shown, on the page and on the phone."""
    sets, cards = _sets(db), _holdings(db)
    return [
        overview(db, sets, cards),
        completion(sets),
        price_trend(db, sources.today()),
        paid_against_worth(cards),
        grades(db),
        deals(db),
    ]


def add_routes(app: FastAPI, templates: Any, db: DB) -> None:
    """GET /api/v1/reports, for the phone. The page's own route draws the same sections."""
    reports.mount(app, templates, build=lambda: build(db), page=False)
