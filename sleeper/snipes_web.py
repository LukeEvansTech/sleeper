"""Review on the phone or web. An alert, deep link or GET can never authorize a bid."""

from __future__ import annotations

import datetime as dt
import hmac
import time
from typing import Callable

from fastapi import BackgroundTasks, FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import RedirectResponse

from . import snipes
from .config import Settings
from .db import DB

PER_PAGE = 50


def links(db: DB, s: Settings, rows: list[dict]) -> None:
    """Give the phone and the site the same review link in place of the higher manual bid."""
    bids = {
        x["item_id"]: x
        for x in db.all(
            "SELECT item_id,bid,state FROM snipes WHERE state IN (?,?,?,?) OR (? AND state='review')",
            *snipes.RESERVED,
            s.sniping,
        )
    }
    for r in rows:
        if r["kind"] == "psa" and (q := bids.get(r["item_id"])):
            r["review"] = s.common.link(f"/snipes/{r['item_id']}")
            r["snipe_label"] = f"{snipes.LABELS[q['state']]} · ${q['bid']/100:.2f}"


def add_routes(app: FastAPI, db: DB, s: Settings, page: Callable) -> None:
    def render(request: Request, item: str = "", error: str = "", status: int = 200, *, p: int = 1):
        with db.tx() as c:
            total, held, prints = snipes.reserved(c)
        common = {
            "reserved": total,
            "budget": s.snipes.budget,
            "labels": snipes.LABELS,
            "enabled": s.sniping,
        }
        if item:
            row = db.one(
                """SELECT s.*, l.img, l.usd, l.active, l.ends AS listing_end FROM snipes s
                           LEFT JOIN listings l ON l.item_id=s.item_id AND l.kind='psa'
                           WHERE s.item_id=?""",
                item,
            )
            if not row or (not s.sniping and row["state"] == "review"):
                raise HTTPException(404, "Snipe not found")
            q = dict(row)
            if q["state"] == "scheduled":
                q["ends"] = snipes.auction_end(q)
            why = ""
            if q["state"] == "review":
                if (
                    not q["active"]
                    or dt.datetime.fromisoformat(q["ends"]) <= dt.datetime.now() + snipes.BUFFER
                ):
                    why = "The listing is inactive or too close to its end."
                elif not snipes.has_recipient(db, s):
                    why = "Register a phone or configure notifications before approving a bid."
                elif q["want_id"] in held or snipes.overlaps(q["printing"], prints):
                    why = "Another snipe for this want is reserved."
                elif q["bid"] + q["delivery"] + total > s.snipes.budget * 100:
                    why = "This snipe would exceed the budget."
                else:
                    with db.tx() as c:
                        if not snipes.current(c, db, s, q):
                            why = "The listing or want changed. Wait for a new sweep."
            response = page(
                request,
                "snipe.html",
                q=q,
                why=why,
                error=error,
                release=snipes.releasable(q),
                **common,
            )
            if (
                request.method == "GET"
                and q["state"] in ("checking", "sending")
                and time.time() - q["updated"] < 300
            ):
                response.headers["Refresh"] = "5"
        else:
            rows = db.all(
                """SELECT * FROM snipes WHERE ? OR state!='review'
                   ORDER BY CASE state WHEN 'uncertain' THEN 0 WHEN 'checking' THEN 1
                            WHEN 'sending' THEN 1 WHEN 'review' THEN 2 WHEN 'scheduled' THEN 3 ELSE 4 END,
                            CASE WHEN state='review' THEN ends END, updated DESC, item_id
                   LIMIT ? OFFSET ?""",
                s.sniping,
                PER_PAGE + 1,
                (p - 1) * PER_PAGE,
            )
            response = page(
                request,
                "snipes.html",
                rows=rows[:PER_PAGE],
                p=p,
                more=len(rows) > PER_PAGE,
                **common,
            )
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "Referrer-Policy": "same-origin",
                "Content-Security-Policy": "frame-ancestors 'none'; form-action 'self'; base-uri 'none'",
            }
        )
        response.status_code = status
        return response

    @app.get("/snipes")
    def index(request: Request, p: int = Query(1, ge=1, le=1_000_000)):
        return render(request, p=p)

    @app.get("/snipes/{item}")
    def review(request: Request, item: str):
        return render(request, item)

    if not s.sniping:
        return

    @app.post("/snipes/{item}")
    def decide(
        request: Request,
        item: str,
        tasks: BackgroundTasks,
        ticket: str = Form(""),
        decision: str = Form(""),
        key: str = Form(""),
    ):
        if request.headers.get("origin") != s.snipe_origin or not hmac.compare_digest(
            key.strip().encode(), s.snipes.key.strip().encode()
        ):
            return render(
                request, item, "Approval refused. Check the site address and approval key.", 403
            )
        try:
            approved = snipes.decide(db, s, item, ticket, decision)
        except snipes.Refused as exc:
            return render(request, item, str(exc), 409)
        if approved:
            tasks.add_task(snipes.submit, db, s, approved)
        return RedirectResponse(f"/snipes/{item}", status_code=303)
