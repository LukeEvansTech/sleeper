"""Review on the phone or web. An alert, deep link or GET can never authorize a bid."""

from __future__ import annotations

import datetime as dt
import hmac
import time
from typing import Callable

from fastapi import BackgroundTasks, FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse

from . import api, pictures, snipes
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
    def proposal(item: str) -> tuple[dict, str, int, snipes.BidRange | None]:
        with db.tx() as c:
            c.execute("BEGIN")
            total, held, prints = snipes.reserved(c)
            row = c.execute(
                """SELECT s.*, l.img, l.pic, l.usd, l.active, l.ends AS listing_end FROM snipes s
                           LEFT JOIN listings l ON l.item_id=s.item_id AND l.kind='psa'
                           WHERE s.item_id=?""",
                (item,),
            ).fetchone()
            if not row or (not s.sniping and row["state"] == "review"):
                raise HTTPException(404, "Snipe not found")
            q = dict(row)
            if q["state"] == "scheduled":
                q["ends"] = snipes.auction_end(q)
            why = ""
            limits = None
            if q["state"] == "review":
                end = api.stamp(q["ends"])
                if not end:
                    raise HTTPException(409, "The auction end is unknown. Wait for a new sweep.")
                if (
                    not q["active"]
                    or dt.datetime.fromisoformat(end)
                    <= dt.datetime.now().astimezone() + snipes.BUFFER
                ):
                    why = "The listing is inactive or too close to its end."
                elif not snipes.has_recipient(db, s):
                    why = "Register a phone or configure notifications before approving a bid."
                elif q["want_id"] in held or snipes.overlaps(q["printing"], prints):
                    why = "Another snipe for this want is reserved."
                else:
                    limits = snipes.current(c, db, s, q, total)
                    if not limits:
                        why = "The listing or want changed. Wait for a new sweep."
                    elif limits.maximum < limits.minimum:
                        why = "This snipe would exceed the budget."
        return q, why, total, limits

    @app.get("/api/v1/snipes/{item}")
    def phone_review(item: str):
        q, why, total, limits = proposal(item)
        if not why and limits and not limits.allows(q["bid"]):
            why = "This snipe would exceed the budget."
        return JSONResponse(
            {
                "item_id": item,
                "title": q["title"],
                "image": pictures.url(q),
                "image_full": pictures.preview(q),
                "ends": api.stamp(q["ends"]),
                "last_bid": q["usd"],
                "median": q["median"],
                "sales": q["sales"],
                "bid": q["bid"] / 100,
                "delivery": q["delivery"] / 100,
                "delivered": (q["bid"] + q["delivery"]) / 100,
                "reserved": total / 100,
                "budget": s.snipes.budget if s.sniping else None,
                "state": q["state"],
                "label": snipes.LABELS[q["state"]],
                "reason": why,
                "ticket": q["ticket"] if q["state"] == "review" else None,
            },
            headers={"Cache-Control": "no-store"},
        )

    def render(
        request: Request,
        item: str = "",
        error: str = "",
        status: int = 200,
        *,
        p: int = 1,
        draft: str | None = None,
    ):
        common = {
            "budget": s.snipes.budget,
            "labels": snipes.LABELS,
            "enabled": s.sniping,
        }
        if item:
            q, why, total, limits = proposal(item)
            response = page(
                request,
                "snipe.html",
                reserved=total,
                q=q,
                why=why,
                limits=limits,
                draft=draft,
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
            with db.tx() as c:
                total = snipes.reserved(c)[0]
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
                reserved=total,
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

    def decide(
        request: Request,
        item: str,
        tasks: BackgroundTasks,
        ticket: str,
        decision: str,
        key: str,
        bid: str | None = None,
    ):
        if request.headers.get("origin") != s.snipe_origin or not hmac.compare_digest(
            key.strip().encode(), s.snipes.key.strip().encode()
        ):
            raise HTTPException(403, "Approval refused. Check the site address and approval key.")
        try:
            approved = snipes.decide(db, s, item, ticket, decision, bid)
        except snipes.Refused as exc:
            raise HTTPException(409, str(exc)) from exc
        if approved:
            tasks.add_task(snipes.submit, db, s, approved)

    @app.post("/api/v1/snipes/{item}")
    def phone_decide(request: Request, item: str, tasks: BackgroundTasks, body: dict[str, str]):
        action = body.get("decision", "")
        if action not in ("approve", "skip"):
            raise HTTPException(400, "Choose whether to approve or skip this bid.")
        decide(request, item, tasks, body.get("ticket", ""), action, body.get("key", ""))
        return {"state": "checking" if action == "approve" else "skipped"}

    @app.post("/snipes/{item}")
    def web_decide(
        request: Request,
        item: str,
        tasks: BackgroundTasks,
        ticket: str = Form(""),
        decision: str = Form(""),
        key: str = Form(""),
        bid: str = Form(""),
    ):
        try:
            decide(request, item, tasks, ticket, decision, key, bid)
        except HTTPException as exc:
            return render(
                request, item, exc.detail, exc.status_code, draft=bid if len(bid) <= 10 else ""
            )
        return RedirectResponse(f"/snipes/{item}", status_code=303)
