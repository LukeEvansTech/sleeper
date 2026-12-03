"""Cards Luke now has: "Got it" on a want switches it off and moves it from Wants to the Owned page,
which shows the grade, the day and what PSA 10 copies have sold for since. "Want again" undoes it.

Sold comps keep their want, so an owned card's value stays visible; sweeps skip it like any paused want.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from statistics import median

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from . import match, photos
from .db import DB

COMPS = 5  # recent PSA 10 sales the value is the median of


def unowned(db: DB) -> list[dict]:
    """Every want but the owned ones: the Wants page lists these."""
    owned = db.owned()
    return [w for w in db.wants() if w["_id"] not in owned]


def value(db: DB, w: dict) -> dict | None:
    """Median of the last COMPS PSA 10 sales of the card, with how many and the latest date. Split
    prints share their family's comps, so a print with a card list counts only sales in its star
    bucket: "SR★★" is 2, "UR" with no star is "-"."""
    cards = str(w.get("cards") or "")
    stars = cards.count("★")
    bucket = (
        (str(stars) if stars else "-") if cards.strip() else ""
    )  # "": the card list says nothing
    rows = db.all(
        "SELECT usd, date FROM sold WHERE want_id = ? AND kind = 'psa' AND (? = '' OR star = ?) "
        "ORDER BY date DESC LIMIT ?",
        match.comp_id(w),
        bucket,
        bucket,
        COMPS,
    )
    if not rows:
        return None
    return {"usd": median(r["usd"] for r in rows), "n": len(rows), "last": rows[0]["date"]}


def add_routes(app: FastAPI, db: DB, refs_dir: Path, page: Callable[..., HTMLResponse]) -> None:
    @app.get("/owned", response_class=HTMLResponse)
    def owned_page(request: Request):
        owned = db.owned()
        cards = []
        for w in db.wants():
            if w["_id"] not in owned:
                continue
            refs = photos.refs_for(w, refs_dir)
            kept = [r for r in refs if r.name not in set(w.get("skip") or [])] or refs
            cards.append(
                {
                    "w": w,
                    "art": kept[0].name if kept else "",
                    "value": value(db, w),
                    **owned[w["_id"]],
                }
            )
        cards.sort(key=lambda c: (c["w"].get("set", ""), c["w"]["who"]))
        total = sum(c["value"]["usd"] for c in cards if c["value"])
        return page(request, "owned.html", cards=cards, total=total)

    @app.post("/wants/{want_id}/owned")
    async def got_it(request: Request, want_id: int):
        if not db.want(want_id):
            raise HTTPException(404, "want not found")
        grade = str((await request.form()).get("grade") or "").strip()[:20] or "PSA 10"
        db.mark_owned(want_id, grade)
        return RedirectResponse("/owned", status_code=303)

    @app.post("/wants/{want_id}/want-again")
    def want_again(want_id: int):
        if not db.want(want_id):
            raise HTTPException(404, "want not found")
        db.want_again(want_id)
        return RedirectResponse(f"/wants/{want_id}", status_code=303)
