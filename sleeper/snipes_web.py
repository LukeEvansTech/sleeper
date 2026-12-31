"""Review on the phone or web. An alert, deep link or GET can never authorize a bid."""

from __future__ import annotations

import datetime as dt
import json
import secrets
import sqlite3
import time
from typing import Callable

from fastapi import BackgroundTasks, FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fieldkit import find, pages

from . import api, gixen, pictures, snipe_market, snipes, sweep, value, watchlist
from .config import Settings
from .db import DB

PER_PAGE = 50
LISTINGS = """SELECT s.*, l.img, l.pic, l.usd, l.bids, l.active, l.star, l.want_id AS listing_want,
                     l.ends AS listing_end FROM snipes s
              LEFT JOIN listings l ON l.item_id=s.item_id AND l.kind=COALESCE(s.manual_kind,'psa')"""


def _on_first_page(bid: dict) -> bool:
    """Results and Gixen-only bids are above the paginated local queue."""
    return bid["status"]["state"] in watchlist.RESULTS or "bid" not in bid


def add_link(s: Settings, r: dict) -> str:
    """Where the site's Add to Gixen leads: the review the phone opens, or Gixen's form with snipes off."""
    if s.sniping:
        return pages.href(f"/snipes/{r['item_id']}", manual=r["kind"])
    return gixen.gixen_link(r["item_id"], r["gixen_bid"])


def links(db: DB, s: Settings, rows: list[dict]) -> None:
    """Give the phone and the site the same review link in place of the higher manual bid."""
    bids = {
        x["item_id"]: x
        for x in db.all(
            """SELECT s.item_id,s.manual_kind,s.bid,s.state,l.usd,l.bids,l.active FROM snipes s
               LEFT JOIN listings l ON l.item_id=s.item_id AND l.kind=COALESCE(s.manual_kind,'psa')
               WHERE s.state IN (?,?,?,?) OR (? AND s.state='review')""",
            *snipes.RESERVED,
            s.sniping,
        )
    }
    observed = watchlist.Index(db, s).bids
    for r in rows:
        bid = observed.get(r["item_id"])
        if bid and _on_first_page(bid):
            r["review"] = s.common.link(f"/snipes#snipe-{r['item_id']}")
            r["snipe_label"] = watchlist.status(bid, r.get("ends"))["label"]
        elif (q := bids.get(r["item_id"])) and r["kind"] == (q["manual_kind"] or "psa"):
            r["review"] = s.common.link(f"/snipes/{r['item_id']}")
            if bid and q["state"] == "scheduled":
                status = watchlist.status(bid, r.get("ends"))
                if status["state"] != "scheduled":
                    r["snipe_label"] = status["label"]
                    continue
            r["snipe_label"] = snipes.LABELS[q["state"]]
            if not snipes.passed(dict(q)):
                r["snipe_label"] += f" · ${q['bid']/100:.2f}"


def add_routes(app: FastAPI, db: DB, s: Settings, page: Callable, *, local_bids: bool) -> None:
    # Old stop notices and polling history still link to details after approvals are disabled.
    polling = watchlist.connected(s)
    details = local_bids or db.one(
        """SELECT 1 FROM snipes WHERE state='stopped'
           OR (? AND state NOT IN ('review','skipped')) LIMIT 1""",
        polling,
    )
    if not details and not polling:
        return

    def terms(c: sqlite3.Connection, q: dict, reserved: tuple[int, set[int], set[str]]):
        _, held, prints = reserved
        why = ""
        limits = None
        if q["state"] == "review":
            end = api.stamp(q["ends"])
            if not end:
                raise HTTPException(409, "The auction end is unknown. Wait for a new sweep.")
            if (
                not q["active"]
                or dt.datetime.fromisoformat(end) <= dt.datetime.now().astimezone() + snipes.BUFFER
            ):
                why = "The listing is inactive or too close to its end."
            elif not snipes.has_recipient(db, s):
                why = "Register a phone or configure notifications before approving a bid."
            elif q["want_id"] in held or snipes.overlaps(q["printing"], prints):
                why = "Another snipe for this want is reserved."
            else:
                limits = snipes.current(c, db, s, q)
                if not limits:
                    why = "The listing, market or want changed. Wait for a new sweep."
        return why, limits

    def proposal(item: str) -> tuple[dict, str, int, snipes.BidRange | None]:
        with db.tx() as c:
            c.execute("BEGIN")
            row = c.execute(LISTINGS + " WHERE s.item_id=?", (item,)).fetchone()
            if not row or (not s.sniping and row["state"] == "review"):
                raise HTTPException(404, "Snipe not found")
            q = dict(row)
            if q["state"] == "scheduled":
                q["ends"] = snipes.auction_end(q)
            reserved = snipes.reserved(c)
            why, limits = terms(c, q, reserved)
            q["passed"] = snipes.passed(q)
            q["market"] = None
            w = DB.read_want(c, q["want_id"])
            if (
                w
                and not q["manual_kind"]
                and q["listing_want"] == w["_id"]
                and not q["star"].startswith("g")
                and snipes.printing(w) == q["printing"]
            ):
                evidence = (
                    limits.market
                    if limits
                    else snipe_market.read(c, s, w, q["star"], db.defaults())
                )
                q["market"] = {
                    k: v for k, v in evidence.items() if k not in ("median_90", "sales_90", "limit")
                }
                if not limits:
                    q["market"]["explanation"] = ""
        return q, why, reserved[0], limits

    def manual_review(item: str, kind: str):
        if not s.sniping:
            raise HTTPException(409, "Snipes are off.")
        if not snipes.has_recipient(db, s):
            raise HTTPException(
                409, "Register a phone or configure notifications before approving a bid."
            )
        with db.tx() as c:
            c.execute("BEGIN IMMEDIATE")
            existing = c.execute("SELECT state FROM snipes WHERE item_id=?", (item,)).fetchone()
            if existing and existing["state"] not in ("expired", "skipped", "stopped"):
                raise HTTPException(409, "Check the existing snipe before bidding again.")
            try:
                r, w = snipes.manual_terms(c, s, item, kind)
            except snipes.Refused as exc:
                raise HTTPException(409, str(exc)) from exc
            total, held, prints = snipes.reserved(c)
            if r["want_id"] in held or snipes.overlaps(r["printing"], prints):
                raise HTTPException(409, "Another snipe for this want is reserved.")
            now = int(time.time())
            c.execute("DELETE FROM bid_drafts WHERE expires<=?", (now,))
            ticket = c.execute(
                """INSERT INTO bid_drafts VALUES(?,?,?,?,?)
                    ON CONFLICT(item_id) DO UPDATE SET kind=excluded.kind,revision=excluded.revision,
                    ticket=CASE WHEN revision=excluded.revision THEN ticket ELSE excluded.ticket END,
                    expires=excluded.expires RETURNING ticket""",
                (item, kind, r["revision"], "manual-" + secrets.token_urlsafe(24), now + 600),
            ).fetchone()[0]
        verdict = sweep.verdict_for(db, s, r, w, *sweep.context(db))
        minimum = snipes.next_bid(r)
        r.update(
            bid=round(verdict.snipe * 100) if verdict.snipe else minimum,
            ticket=ticket,
            state="review",
            manual_kind=kind,
            median=0,
            sales=0,
            market=None,
            passed=0 if verdict.snipe else minimum,
            updated=now,
        )
        return (
            r,
            "",
            total,
            snipes.BidRange(minimum, round(verdict.limit * 100) if verdict.limit else 0, {}),
        )

    def phone_review(item: str, manual: str | None = None):
        q, why, total, limits = (
            manual_review(item, manual) if manual is not None else proposal(item)
        )
        result = {}
        if manual is None:
            index = watchlist.Index(db, s)
            bid = index.bids.get(item)
            if bid and bid["status"]["state"] in watchlist.RESULTS:
                index.page(db, s)
                result = {"observed": bid["status"], "final": bid.get("final")}
                if q["state"] == "review":
                    why = f"Gixen confirmed you {bid['status']['state']} this auction."
        return JSONResponse(
            {
                **result,
                "item_id": item,
                "title": q["title"],
                "image": pictures.url(q),
                "image_full": pictures.preview(q),
                "ends": api.stamp(q["ends"]),
                "last_bid": q["usd"],
                "market": q["market"],
                "median": q["median"],
                "sales": q["sales"],
                "bid": q["bid"] / 100,
                "common_endings": value.COMMON_ENDINGS,
                "minimum_bid": limits.minimum / 100 if limits and not why else None,
                "manual": bool(q["manual_kind"]),
                "maximum_bid": (
                    limits.maximum / 100 if limits and limits.maximum and not why else None
                ),
                "next_bid": q["passed"] / 100 or None,
                "delivery": q["delivery"] / 100,
                "delivered": (q["bid"] + q["delivery"]) / 100,
                "reserved": total / 100,
                "budget": None,
                "state": q["state"],
                "label": snipes.LABELS[q["state"]],
                "reason": why,
                "ticket": q["ticket"] if q["state"] == "review" and not result else None,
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
        review: str = "",
        search: str = "",
        draft: str | None = None,
        manual: str | None = None,
    ):
        nonce = secrets.token_urlsafe(18)

        def moving(rows) -> bool:
            """Whether a bid is on its way. Never beside an open bid editor: it would be replaced."""
            return (
                request.method == "GET"
                and not review
                and any(
                    row["state"] in ("checking", "sending") and time.time() - row["updated"] < 300
                    for row in rows
                )
            )

        index = watchlist.Index(db, s)
        tracking = index.page(db, s)
        # A result and its reservation share one row. Bids made directly in Gixen
        # have no local decision or maximum, and may have no listing here either.
        observed = {key for key, bid in index.bids.items() if _on_first_page(bid)}
        common = {
            "nonce": nonce,
            "tracking": tracking,
            "labels": snipes.LABELS,
            "enabled": s.sniping,
            "error": error,
            "draft": draft,
            "common_endings": value.COMMON_ENDINGS,
        }
        if item:
            # After an approval the same address shows the snipe it made.
            made = manual is None or db.one(
                "SELECT 1 FROM snipes WHERE item_id=? AND state NOT IN ('expired','skipped','stopped')",
                item,
            )
            try:
                q, why, total, limits = (
                    proposal(item) if made else manual_review(item, manual or "")
                )
            except HTTPException as exc:
                if made:
                    raise
                refused = page(request, "snipe_refused.html", why=exc.detail)
                refused.headers["Cache-Control"] = "no-store"
                refused.status_code = exc.status_code
                return refused
            response = page(
                request,
                "snipe.html",
                manual=None if made else manual,
                observed=index.bids.get(item),
                reserved=total,
                q=q,
                why=why,
                limits=limits,
                release=snipes.releasable(q),
                **common,
            )
            if moving([q]):
                response.headers["Refresh"] = "5"
        else:
            with db.tx() as c:
                c.execute("BEGIN")
                reserved = snipes.reserved(c)
                # An expired proposal was never bid on here. It stays only with a result from Gixen.
                rows = [
                    dict(row)
                    for row in c.execute(
                        LISTINGS + """ WHERE s.state!='skipped' AND (? OR s.state!='review')
                        AND (s.state!='expired'
                             OR EXISTS (SELECT 1 FROM snipe_results WHERE item_id=s.item_id))
                        AND s.item_id NOT IN (SELECT value FROM json_each(?))
                        AND found(?, s.title, json_extract(?, '$.' || s.state),
                                  json_extract(?, '$."' || s.item_id || '"'))
                        ORDER BY CASE s.state WHEN 'uncertain' THEN 0 WHEN 'checking' THEN 1
                            WHEN 'sending' THEN 1 WHEN 'review' THEN 2 WHEN 'scheduled' THEN 3 ELSE 4 END,
                            CASE WHEN s.state='review' THEN s.ends END, s.updated DESC, s.item_id
                        LIMIT ? OFFSET ?""",
                        (
                            s.sniping,
                            json.dumps(sorted(observed)),
                            search,
                            json.dumps(snipes.LABELS),
                            json.dumps({k: b["status"]["label"] for k, b in index.bids.items()}),
                            PER_PAGE + 1,
                            (p - 1) * PER_PAGE,
                        ),
                    )
                ]
                # Only the expanded row needs the full eligibility checks.
                why, limits = "", None
                visible = rows[:PER_PAGE]
                for row in visible:
                    if row["state"] == "scheduled":
                        row["ends"] = snipes.auction_end(row)
                        row["observed"] = index.bids.get(row["item_id"])
                    row["ends"] = api.stamp(row["ends"])
                    row["passed"] = snipes.passed(row)
                    if row["state"] == "review" and row["item_id"] == review and row["ends"]:
                        why, limits = terms(c, row, reserved)
                # of the whole queue: a search can bring in a row this page was sent without
                waiting = c.execute("SELECT state, updated FROM snipes").fetchall()
            if request.method == "GET" and p > 1 and not rows:
                # a decision took the page's last row
                return RedirectResponse(pages.href("/snipes", q=search), status_code=303)
            matches = [
                b
                for b in tracking["snipes"]
                if p == 1
                and b["item_id"] in observed
                and find.matches(search, b["title"], b["status"]["label"])
            ]
            results = [b for b in matches if b["status"]["state"] in watchlist.RESULTS]
            response = page(
                request,
                "snipes.html",
                results=sorted(results, key=lambda b: b.get("ends") or "", reverse=True),
                direct=[b for b in matches if b["status"]["state"] not in watchlist.RESULTS],
                reserved=reserved[0],
                review=review,
                search=search,
                why=why,
                limits=limits,
                rows=visible,
                p=p,
                more=len(rows) > PER_PAGE,
                moving=moving(waiting),
                **common,
            )
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "Referrer-Policy": "same-origin",
                "Content-Security-Policy": (
                    "frame-ancestors 'none'; form-action 'self'; base-uri 'none'; "
                    f"script-src 'self' 'nonce-{nonce}'"
                ),
            }
        )
        response.status_code = status
        return response

    @app.get("/snipes")
    def index(
        request: Request, p: int = Query(1, ge=1, le=1_000_000), review: str = "", q: str = ""
    ):
        return render(request, p=p, review=review, search=q)

    if not details:
        return  # No local bids to inspect.

    app.get("/api/v1/snipes/{item}")(phone_review)

    @app.get("/snipes/{item}")
    def review(request: Request, item: str, manual: str | None = None):
        return render(request, item, manual=manual)

    if not s.sniping:
        return

    def decide(
        request: Request,
        item: str,
        tasks: BackgroundTasks,
        ticket: str,
        decision: str,
        bid: str | None = None,
    ):
        # Match the gateway's decision paths exactly, before any URL decoding.
        if request.scope.get("raw_path") not in (
            f"/snipes/{item}".encode(),
            f"/api/v1/snipes/{item}".encode(),
        ):
            raise HTTPException(403, "Use the original review link.")
        if request.headers.get("origin") != s.snipe_origin:
            raise HTTPException(403, "Approval refused. Check the site address.")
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
            raise HTTPException(400, "Choose whether to approve or dismiss this bid.")
        decide(request, item, tasks, body.get("ticket", ""), action, body.get("bid"))
        return {"state": "checking" if action == "approve" else "skipped"}

    @app.post("/snipes/{item}")
    def web_decide(
        request: Request,
        item: str,
        tasks: BackgroundTasks,
        ticket: str = Form(""),
        decision: str = Form(""),
        p: int | None = Query(None, ge=1, le=1_000_000),
        bid: str = Form(""),
        q: str = "",
        manual: str | None = None,
    ):
        try:
            decide(request, item, tasks, ticket, decision, bid)
        except HTTPException as exc:
            return render(
                request,
                "" if p else item,
                exc.detail,
                exc.status_code,
                p=p or 1,
                review=item if decision == "approve" else "",
                search=q,
                draft=bid if len(bid) <= 10 else "",
                manual=manual,
            )
        if p is not None or decision == "skip":
            return RedirectResponse(
                pages.href("/snipes", p=p if p and p > 1 else None, q=q), status_code=303
            )
        return RedirectResponse(f"/snipes/{item}", status_code=303)
