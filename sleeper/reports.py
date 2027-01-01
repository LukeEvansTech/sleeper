"""Market reports and explicit, printing-specific review actions."""

from __future__ import annotations

import logging
import math
import secrets
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fieldkit import chart, net, scheduler

from . import (
    cardtrader,
    catalogue,
    catalogue_quota,
    figures,
    find,
    market,
    match,
    pricecharting,
    printings,
    quota,
)
from . import report_sources as sources
from .config import Settings
from .db import DB
from .market import PI, identity

LOG = logging.getLogger(__name__)
PAGE = 35
SORTS = [
    ("name", "Card name"),
    ("volume", "Most sales"),
    ("gain", "Biggest 30-day gains"),
    ("fall", "Biggest 30-day falls"),
    ("quiet", "Oldest sale or missing"),
    ("value", "Highest median"),
]


def order(row: dict, sort: str):
    result = row["stats"]
    delta = result["windows"][30]["change"]
    if sort == "volume":
        return -result["count"]
    if sort == "value":
        return -(result["median"] or 0)
    if sort == "quiet":
        return -result["age"] if result["age"] is not None else -math.inf
    if sort in ("gain", "fall"):
        return (delta if sort == "fall" else -delta) if delta is not None else math.inf
    return row["w"]["who"].casefold()


def summary(db: DB, scope: str, q: str, sort: str, index: int, review: bool) -> dict:
    rows = market.overview(db, sources.today(), scope == "owned")
    pending = sum(r["review"] for r in rows)
    rows = [
        r
        for r in rows
        if (r["review"] or not review) and find.matches(q, find.want(r["w"], r["grade"]))
    ]
    rows.sort(key=lambda r: order(r, sort))
    index = max(0, min(index, (len(rows) - 1) // PAGE))
    links = [
        {
            "name": name,
            "href": "/reports?"
            + urlencode({"scope": scope, "q": q, "sort": sort, "index": i, "review": int(review)})
            + "#market",  # the table is under the figures: open the next page at it
        }
        for name, i in (("Previous", index - 1), ("Next", index + 1))
        if 0 <= i and i * PAGE < len(rows)
    ]
    health = sources.health(db)
    return {
        "rows": rows[index * PAGE : (index + 1) * PAGE],
        "total": len(rows),
        "pending": pending,
        "recent": sum(bool(r["stats"]["count"]) for r in rows),
        "strong": sum(r["stats"]["confidence"] == "Strong" for r in rows),
        "health": health,
        "links": links,
        "sorts": SORTS,
        "index": index + 1,
        "pages": math.ceil(len(rows) / PAGE),
        "scope": scope,
        "q": q,
        "sort": sort,
        "review": review,
    }


def series(stats: dict) -> dict:
    points = [
        (
            r["date"],
            r["usd"],
            f"{r['source']} · {r['title']}",
            "https://www.ebay.com/itm/" + r["item_id"] if r["item_id"].isdigit() else "",
        )
        for r in stats["rows"]
        if r["age"] < 180
    ]
    if len(points) < 2:
        return {}
    return chart.line(
        [
            {
                "name": "Five-sale median",
                "points": chart.rolling_median(points, 5),
                "draw": "line",
                "table": False,
            },
            {"name": "Sales", "points": points},
        ],
        money="$",
    )


def detail(db: DB, s: Settings, w: dict, raw_input: str) -> dict:
    now = sources.today()
    by = market.ledger(db)
    grade, star = market.target(w)
    selected = market.report_key(grade, star)
    supported_psa = selected[0] == "psa" and selected[1] != "unsupported"
    data = market.evidence(db, w)
    pi = data.get(PI, {})
    raw = market.stats(market.sales(by, w, "raw", star), now)
    ten = market.stats(market.sales(by, w, "psa", star), now)
    if selected == ("raw", star):
        summary_stats = raw
    elif selected == ("psa", star):
        summary_stats = ten
    else:
        summary_stats = market.stats(market.sales(by, w, *selected), now)
    extras = []
    for entry, rows in sorted(by.items()):
        if len(entry) != 3 or entry[0] != match.comp_id(w):
            continue
        _, kind, b = entry
        if (kind, b) in (selected, ("raw", star)):
            continue
        extras.append(
            {
                "label": match.label(kind, b) + " " + match.star_label(b),
                "stats": market.stats(rows, now),
            }
        )
    pop, history = market.population(db, w, data, star, now)
    pop_chart = (
        chart.line(
            [
                {
                    "name": "PSA 10 population",
                    "draw": "both",
                    "points": [(x["day"], x["gems"]) for x in history],
                }
            ]
        )
        if len(history) > 1
        else {}
    )
    price = market.amount(raw_input) if raw_input else raw["median"]
    if raw_input and not price:
        raise HTTPException(400, "Enter a positive raw price in US dollars.")
    expected = ten["median"]
    guide = pi.get("grades", {}).get(grade)
    verdict, gap = market.confidence(summary_stats, guide)
    grades = market.grading(s, pop, db.gem_rates().get(w.get("set")), price, expected)
    regional = data.get(sources.REGION, {})
    if regional.get("grade") != grade or regional.get("checked", 0) < time.time() - 6 * 3600:
        regional = {}
    rate = sources.fx(db)
    delta = None
    if rate and regional.get("GB") and regional.get("US"):
        delta = regional["GB"][0]["price"] - regional["US"][0]["price"] * rate["rate"]
    return {
        "w": w,
        "grade": grade,
        "star": star,
        "stats": summary_stats,
        "ten": ten,
        "raw": raw,
        "extras": extras,
        "history": history,
        "growth": pop_chart,
        "pop": pop,
        "model": grades,
        "fees": s.grading_fee,
        "shipping": s.grading_ship,
        "raw_input": raw_input,
        "price": price,
        "expected": expected,
        "pi": pi,
        "guide": guide,
        "confidence": verdict,
        "gap": gap,
        "sales_chart": series(summary_stats),
        "regions": regional,
        "delta": delta,
        "fx": rate,
        "can_compare": s.ebay_api and bool(match.searches(w)) and supported_psa,
        "ct": cardtrader.view(db, s, w),
        "arena": data.get(sources.UA),
        "magic": data.get("Scryfall"),
        "can_magic": bool(printings.own(w) and not pricecharting.lang_of(w) and not w.get("cards")),
        "stamp": identity(w),
        "pi_quota": catalogue_quota.status(db, "pokeinvest"),
        "can_sales": supported_psa and star == "-",
        "now": int(time.time()),
    }


def add_routes(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    app: FastAPI, db: DB, s: Settings, page: Callable, start_scheduler: bool, templates: Any
) -> None:
    figures.add_routes(app, templates, db)  # the phone reads what the page draws first
    if start_scheduler and s.market_reports:
        scheduler.start("17 * * * *", "UTC", lambda: sources.hourly(db, s), name="Pokémon report")
        scheduler.start(
            "35 20 * * *", "UTC", lambda: sources.daily(db, s), name="Market references"
        )

    def card(wid: int, stamp: str = "") -> dict:
        w = db.want(wid)
        if not w:
            raise HTTPException(404, "Card not found")
        if stamp and stamp != identity(w):
            raise HTTPException(409, "This printing changed. Reopen its report.")
        return w

    @app.get("/reports", response_class=HTMLResponse)
    def reports(
        request: Request,
        scope: str = "owned",
        q: str = "",
        sort: str = "name",
        index: int = 0,
        review: bool = False,
    ):
        if scope not in ("owned", "wants") or sort not in dict(SORTS):
            raise HTTPException(400, "Unknown report filter")
        return page(
            request,
            "reports.html",
            **summary(db, scope, q, sort, index, review),
            sections=figures.build(db),
            automatic=s.market_reports,
            ebay_left=quota.last() if s.ebay_api else -1,
            fx=sources.fx(db),
            pi_quota=catalogue_quota.status(db, "pokeinvest"),
        )

    @app.get("/reports/{wid}", response_class=HTMLResponse)
    def report(request: Request, wid: int, raw: str = ""):
        return page(request, "report.html", **detail(db, s, card(wid), raw))

    @app.post("/reports/{wid}/{action}")
    def update(
        request: Request,
        wid: int,
        action: str,
        stamp: str = Form(...),
        product: str = Form(""),
        token: str = Form(""),
        items: list[str] = Form(default=[]),
    ):
        w = card(wid, stamp)
        if not stamp:
            raise HTTPException(409, "Review the current printing.")
        back = f"/reports/{wid}"
        anchor = "sources"
        pi = market.evidence(db, w).get(PI, {})
        product_id = pi.get("id")
        grade, star = market.target(w)
        try:
            if action == "compare":
                sources.compare(db, w, s)
                anchor = "markets"
            elif action == "cardtrader" and s.cardtrader_token:
                cardtrader.refresh(db, s, w)
                anchor = "cardtrader"
            elif action == "magic":
                sources.magic(db, w)
            elif action == "poke":
                sources.refresh(db, w, product)
            elif action == "disconnect":
                sources.disconnect(db, w)
            elif action == "history" and product_id:
                sources.history(db, w, product_id)
                anchor = "population"
            elif action == "sales" and product_id and star == "-":
                rows, skipped = sources.candidates(db, w, product_id, grade)
                nonce = secrets.token_hex(24)
                catalogue.remember(
                    db,
                    "review:" + nonce,
                    {
                        "wid": wid,
                        "stamp": stamp,
                        "grade": grade,
                        "product": product_id,
                        "rows": rows,
                    },
                    1800,
                )
                return page(
                    request,
                    "report_review.html",
                    w=w,
                    stamp=stamp,
                    grade=grade,
                    rows=rows,
                    skipped=skipped,
                    token=nonce,
                )
            elif action == "accept" and product_id and star == "-":
                review = catalogue.recall(db, "review:" + token)
                if not review or any(
                    review.get(k) != v
                    for k, v in {
                        "wid": wid,
                        "stamp": stamp,
                        "grade": grade,
                        "product": product_id,
                    }.items()
                ):
                    raise HTTPException(409, "This review expired or changed. Review sales again.")
                selected = [r for r in review["rows"] if r["item_id"] in items]
                if not selected or len(selected) != len(set(items)):
                    raise HTTPException(400, "Select the matching sales.")
                added = sources.accept(db, w, product_id, grade, selected)
                db.run("DELETE FROM catalogue_cache WHERE key=?", "review:" + token)
                return RedirectResponse(back + f"?added={added}#sales", 303)
            elif action == "remove":
                db.run(
                    "DELETE FROM report_sales WHERE want_id=? AND identity=? AND item_id=?",
                    wid,
                    stamp,
                    product,
                )
                anchor = "sales"
            else:
                raise HTTPException(400, "This source needs a matching card.")
        except catalogue_quota.Limited as exc:
            raise HTTPException(429, str(exc), headers=exc.headers) from exc
        except (
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            AttributeError,
            OSError,
            RuntimeError,
            net.RequestError,
        ) as exc:
            LOG.warning("Report %s failed (%s)", action, type(exc).__name__)
            message = "Could not verify the source or its available requests. Saved sales are unchanged. Try again later."
            if action == "cardtrader":
                message = "Could not check CardTrader. Any previous offers are still shown with their age."
            if isinstance(exc, sources.BudgetReserved):
                message = (
                    "Comparison paused. An eBay sweep is running, the balance is unavailable "
                    "or the remaining calls are reserved for scheduled checks."
                )
            return page(
                request,
                "report.html",
                **detail(db, s, card(wid), ""),
                problem=message,
            )
        return RedirectResponse(back + "#" + anchor, 303)
