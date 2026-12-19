"""Review on the phone or web. An alert, deep link or GET can never authorize a bid."""

from __future__ import annotations

import datetime as dt
import hmac
import time
from typing import Callable

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from . import snipes
from .config import Settings
from .db import DB


def links(db: DB, s: Settings, rows: list[dict]) -> None:
    """Give the phone and the site the same review link in place of the higher manual bid."""
    bids = {
        x["item_id"]: x
        for x in db.all(
            "SELECT item_id,bid,state FROM snipes WHERE state IN ('review','checking','sending','scheduled','uncertain')"
        )
    }
    for r in rows:
        if r["kind"] == "psa" and (q := bids.get(r["item_id"])):
            r["review"] = s.common.link(f"/snipes/{r['item_id']}")
            r["snipe_label"] = f"{snipes.LABELS[q['state']]} · ${q['bid']/100:.2f}"


def add_routes(app: FastAPI, db: DB, s: Settings, page: Callable) -> None:
    def render(request: Request, item: str = "", error: str = "", status: int = 200):
        with db.tx() as c:
            total, held, prints = snipes.reserved(c)
        common = {"reserved": total, "budget": s.snipes.budget, "labels": snipes.LABELS}
        if item:
            row = db.one(
                """SELECT s.*, l.img, l.usd, l.active FROM snipes s
                           LEFT JOIN listings l ON l.item_id=s.item_id AND l.kind='psa'
                           WHERE s.item_id=?""",
                item,
            )
            if not row:
                raise HTTPException(404, "Snipe not found")
            q = dict(row)
            why = ""
            if q["state"] == "review":
                if (
                    not q["active"]
                    or dt.datetime.fromisoformat(q["ends"]) <= dt.datetime.now() + snipes.BUFFER
                ):
                    why = "The listing is inactive or too close to its end."
                elif q["want_id"] in held or q["printing"] in prints:
                    why = "Another snipe for this want is reserved."
                elif q["bid"] + q["delivery"] + total > s.snipes.budget * 100:
                    why = "This snipe would exceed the budget."
            response = page(
                request,
                "snipe.html",
                q=q,
                why=why,
                error=error,
                release=q["state"] in snipes.RESERVED and time.time() - q["updated"] > 300,
                **common,
            )
        else:
            rows = db.all("""SELECT * FROM snipes
                           ORDER BY CASE state WHEN 'review' THEN 1 WHEN 'checking' THEN 2
                           WHEN 'uncertain' THEN 2 WHEN 'scheduled' THEN 3 ELSE 4 END,
                           CASE WHEN state='review' THEN ends END, updated DESC""")
            response = page(request, "snipes.html", rows=rows, **common)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "frame-ancestors 'none'; form-action 'self'; base-uri 'none'",
            }
        )
        response.status_code = status
        return response

    @app.get("/snipes")
    def index(request: Request):
        return render(request)

    @app.get("/snipes/{item}")
    def review(request: Request, item: str):
        return render(request, item)

    @app.post("/snipes/{item}")
    def decide(
        request: Request,
        item: str,
        ticket: str = Form(""),
        decision: str = Form(""),
        key: str = Form(""),
    ):
        if request.headers.get("origin") != s.common.public_url or not hmac.compare_digest(
            key.encode(), s.snipes.key.encode()
        ):
            return render(
                request, item, "Approval refused. Check the site address and approval key.", 403
            )
        try:
            snipes.decide(db, s, item, ticket, decision)
        except snipes.Refused as exc:
            return render(request, item, str(exc), 409)
        return RedirectResponse(f"/snipes/{item}", status_code=303)
