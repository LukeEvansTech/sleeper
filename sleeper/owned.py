"""Cards Luke now has: "Owned" on a want switches it off and moves it from Wants to the Owned page,
which shows the grade, the day and what the card is worth. "Want again" undoes it.

A PSA 10 is worth the median of its recent PSA 10 sales; a card with none, or another grade, falls
back on the market price a price guide gave for it (POST /api/owned/{id}/market, sent by the
Collectr import). Sold comps keep their want; sweeps skip an owned card like any paused want.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from statistics import median
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fieldkit import pages

from . import cards as cardview
from . import find, match, photos
from .db import DB
from .groups import UA_RARITY

# The Owned page's words beside the total and for a card with no price, on the page and the phone.
WORTH_NOTE = "recent PSA 10 sales, else Collectr's market price"
NO_PRICE = "No price yet"
COMPS = 5  # recent PSA 10 sales the value is the median of
DEFAULT_GRADE = "PSA 10"
GRADE_MAX = 20  # longer grades are cut, as the form's maxlength
# The Owned button's words, on the page of a want and the phone; a grade left blank is the default.
OWN: dict[str, Any] = {
    "label": "Owned",
    "title": "Mark as owned",
    "grade": DEFAULT_GRADE,
    "grade_label": "Grade",
    "grade_placeholder": f"{DEFAULT_GRADE} if left blank",
    "grades": ["PSA 10", "PSA 9", "BGS 10", "BGS 9.5", "CGC 10", "Raw"],
    "submit_label": "Owned",
}


def own_button(want_id: int, owned: dict[int, dict]) -> dict | None:
    """The Owned button for a want still wanted; an owned one offers Want again instead."""
    return None if want_id in owned else OWN


def mark(db: DB, want_id: int, grade: str) -> str | None:
    """Mark a want owned at the grade as typed (trimmed, cut to GRADE_MAX, blank is the default)."""
    grade = grade.strip()[:GRADE_MAX] or DEFAULT_GRADE
    return grade if db.mark_owned(want_id, grade) else None


def unowned(db: DB) -> list[dict]:
    """Every want but the owned ones: the Wants page lists these."""
    owned = db.owned()
    return [w for w in db.wants() if w["_id"] not in owned]


def copies(grade: str) -> int:
    """ "PSA 10 x2" is two copies."""
    m = re.search(r"\bx(\d+)$", grade.strip())
    return int(m.group(1)) if m else 1


def worth(db: DB, w: dict, own: dict) -> dict | None:
    """What one copy is worth: recent PSA 10 sales for a PSA 10, else the stored market price."""
    sold = value(db, w) if own["grade"].startswith("PSA 10") else None
    if sold:
        return sold | {"source": "sold"}
    if own.get("market_usd"):
        return {"usd": own["market_usd"], "last": own.get("market_on") or "", "source": "market"}
    return None


def value(db: DB, w: dict) -> dict | None:
    """Median of the last COMPS PSA 10 sales of the card, with how many and the latest date. Split
    prints share their family's comps, so a print whose card list names one rarity counts only sales
    in its star bucket: "SR★★" is 2, "UR" is "-". None named, or several, leave every sale in."""
    found = {a + b for a, b in UA_RARITY.findall(str(w.get("cards") or ""))}
    stars = next(iter(found)).count("★") if len(found) == 1 else None
    bucket = "" if stars is None else str(stars) if stars else "-"
    rows = db.all(
        "SELECT usd, date FROM sold WHERE want_id = ? AND kind = 'psa' AND (? = '' OR star = ?) "
        "AND star NOT LIKE 'g%' "  # a lower grade's sales say nothing of a PSA 10's worth
        "ORDER BY date DESC LIMIT ?",
        match.comp_id(w),
        bucket,
        bucket,
        COMPS,
    )
    if not rows:
        return None
    return {"usd": median(r["usd"] for r in rows), "n": len(rows), "last": rows[0]["date"]}


def listed(db: DB, refs_dir: Path) -> list[dict]:
    """The owned cards as the Owned page and /api/v1/owned list them, by set then name."""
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
                "value": worth(db, w, owned[w["_id"]]),
                "copies": copies(owned[w["_id"]]["grade"]),
                **owned[w["_id"]],
            }
        )
    cards.sort(key=lambda c: (c["w"].get("set", ""), c["w"]["who"]))
    return cards


def worth_total(cards: list[dict]) -> float:
    """What the cards are worth together: the page's "Worth about"."""
    return sum(c["value"]["usd"] * c["copies"] for c in cards if c["value"])


def add_routes(app: FastAPI, db: DB, refs_dir: Path, page: Callable[..., HTMLResponse]) -> None:
    @app.get("/owned", response_class=HTMLResponse)
    def owned_page(request: Request):
        return show(request, False)

    def show(request: Request, conflict: bool):
        cards = listed(db, refs_dir)
        total = worth_total(cards)
        tiles = [
            {
                "id": f"own-{c['w']['_id']}",
                "href": f"/wants/{c['w']['_id']}",
                "name": c["w"]["who"],
                "pic": f"/refs/{c['art']}" if c["art"] else "",
                "closed": False,
                "franchise": cardview.of(c["w"]),
                "q": find.want(c["w"], c["grade"]),
            }
            for c in cards
        ]
        return page(
            request,
            "owned.html",
            conflict=conflict,
            cards=cards,
            total=total,
            tiles=cardview.grouped(tiles),
            worth_note=WORTH_NOTE,
            no_price=NO_PRICE,
        )

    @app.post("/wants/{want_id}/owned")
    async def got_it(request: Request, want_id: int):
        grade = str((await request.form()).get("grade") or "")
        try:
            got = mark(db, want_id, grade)
        except KeyError as exc:
            raise pages.not_found("Want not found", "Open Wants", "/wants") from exc
        if got is None:
            response = show(request, True)
            response.status_code = 409
            return response
        return RedirectResponse("/owned", status_code=303)

    @app.post("/api/owned/{want_id}/market")
    async def market(request: Request, want_id: int) -> dict:
        """{"usd": price per copy, "as_of": "YYYY-MM-DD"} from a price guide."""
        try:
            body = await request.json()
            usd = float(body["usd"])
        except (KeyError, TypeError, ValueError) as e:  # bad JSON is a ValueError too
            raise HTTPException(400, "usd must be a number") from e
        as_of = str(body.get("as_of") or "")[:10]
        if not (0 < usd < 10_000_000) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", as_of):
            raise HTTPException(400, "usd must be positive and as_of a YYYY-MM-DD date")
        if not db.set_market(want_id, usd, as_of):
            raise HTTPException(404, "not an owned card")
        return {"want_id": want_id, "usd": usd, "as_of": as_of}

    @app.post("/wants/{want_id}/want-again")
    def want_again(want_id: int):
        if not db.want(want_id):
            raise pages.not_found("Want not found", "Open Wants", "/wants")
        db.want_again(want_id)
        return RedirectResponse(f"/wants/{want_id}", status_code=303)
