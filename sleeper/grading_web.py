"""The Grading pages: cards away being graded, a table for each state, and the forms that change them."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fieldkit import pages

from . import cards as cardview
from . import find, grading, photos
from .db import DB
from .grading import Refused
from .groups import ordered_sets

DONE = {
    "saved": "Saved.",
    "deleted": "Card deleted.",
    "moved": "Moved to Owned.",
    "submission": "Submission saved.",
    "tosubmit": "Added to Grading, to submit.",
}
OWNERS = (("mine", "Mine"), ("others", "Others"))
STATES = (
    ("submit", "To submit"),
    ("grading", "In grading"),
    ("graded", "Graded"),
    ("done", "Done"),
)


def _grade(text: str) -> float:
    """The number in a grade as written ("10", "BGS 9.5"); -1 for none, below every grade."""
    got = re.search(r"\d+(?:\.\d+)?", text or "")
    return float(got.group()) if got else -1.0


# The Sort choices of the page: each orders the cards inside every table. Added is the default.
SORTS: dict[str, Callable[[dict], Any]] = {
    "name": lambda r: find.fold(r["name"] or r["line"]),
    "set": lambda r: (find.fold(r["set_name"] or r["game"]), r["number"]),
    "grade": lambda r: -_grade(r["grade"]),  # the best grade first, the ungraded last
}
NO_SUBMISSION = "Not in a submission"  # the heading of cards in none, on the page and the phone
GONE = ("Card not found", "Open Grading", "/grading")


def _int(v) -> int | None:
    v = str(v or "")
    return int(v) if v.isdigit() else None


def card_art(db: DB, refs_dir: Path, card) -> str:
    """The art of the linked want, else the card's own picture from its printing."""
    w = db.want(card["want_id"]) if card["want_id"] is not None else None
    if w:
        refs = photos.refs_for(w, refs_dir)
        kept = [r for r in refs if r.name not in set(w.get("skip") or [])] or refs
        if kept:
            return kept[0].name
    return grading.picture(card, refs_dir)


def grouped(db: DB, refs_dir: Path, owner: str = "", state: str = "") -> list[tuple]:
    """The cards as the Grading page and /api/v1/grading group them: (submission or None, cards),
    the cards in no submission first, then each submission, newest first. Each card carries its
    "art" file name and "franchise"; a group may be empty."""
    subs = [dict(s) for s in grading.submissions(db)]
    rows = [
        dict(r)
        | {
            "art": card_art(db, refs_dir, r),
            # the set of the linked want, else the franchise PSA's line names
            "franchise": cardview.franchise(
                (db.want(r["want_id"]) or {}).get("set", "") if r["want_id"] else "",
                f"{r['game']} {r['set_name']}",
            ),
        }
        for r in grading.cards(db, owner, state)
    ]
    return [(None, [r for r in rows if r["submission_id"] is None])] + [
        (s, [r for r in rows if r["submission_id"] == s["id"]]) for s in subs
    ]


# The Wants page's "My copies" filter: which wants each choice keeps, by the word held gives.
HELD = {
    "none": lambda word: not word,
    "submit": lambda word: word == grading.STATE_WORDS[grading.TO_SUBMIT],
    "grading": lambda word: word
    in (grading.STATE_WORDS[grading.IN_GRADING], grading.STATE_WORDS[grading.GRADED]),
}


def held(db: DB, wants: list, keep: str = "") -> tuple[dict[int, str], list]:
    """(want id -> the state, in words, of my copy that is furthest along and not yet in Owned:
    to submit, in grading or graded; a want with no such copy is not in it), and wants cut
    down to the ones the keep choice of HELD names, all of them for any other value."""
    order = (grading.TO_SUBMIT, grading.IN_GRADING, grading.GRADED)
    best: dict[int, str] = {}
    for r in db.all(
        "SELECT want_id, state FROM grading_cards WHERE owner = ? AND want_id IS NOT NULL "
        "AND state IN (?, ?, ?)",
        grading.ME,
        *order,
    ):
        if order.index(r["state"]) >= order.index(best.get(r["want_id"], grading.TO_SUBMIT)):
            best[r["want_id"]] = r["state"]
    have = {k: grading.STATE_WORDS[v] for k, v in best.items()}
    if keep in HELD:
        wants = [w for w in wants if HELD[keep](have.get(w["_id"], ""))]
    return have, wants


def keep(db: DB, rows: list[dict], key: str) -> list[dict]:
    """Listings of the cards with that much in hand (a key of HELD); all of them for another."""
    if key not in HELD:
        return rows
    have = held(db, [])[0]
    return [r for r in rows if HELD[key](have.get(r["want_id"], ""))]


def sections(groups: list, have: dict[int, str], key=lambda w: w["_id"]) -> list:
    """The Wants page in three parts, the ones to chase first: (title, how many wants, the
    (set, wants) groups) for the wants with nothing held, with a copy to submit, and with one in
    grading or graded. A part with no want is left out."""
    out = []
    for title, kind in (
        ("Nothing held", "none"),
        ("To submit", "submit"),
        ("In grading", "grading"),
    ):
        part = [(name, [w for w in ws if HELD[kind](have.get(key(w), ""))]) for name, ws in groups]
        part = [(name, ws) for name, ws in part if ws]
        if part:
            out.append((title, sum(len(ws) for _, ws in part), part))
    return out


def tile_sections(tiles: list[dict]) -> list[tuple[str, int, list]]:
    """The cards view in the same three parts as sections: (title, how many tiles, the tiles by
    franchise). A tile's caption is the word held gives its want."""
    groups = [("", tiles)]
    have = {id(t): t["caption"] for t in tiles}
    return [
        (title, n, cardview.grouped(part[0][1]))
        for title, n, part in sections(groups, have, key=id)
    ]


def add_routes(app: FastAPI, db: DB, refs_dir: Path, page: Callable[..., HTMLResponse]) -> None:
    def want_choices() -> list:
        wants = db.wants()
        sets = ordered_sets((w.get("set", "") for w in wants), db.get("set_order", []))
        return [
            (name or "No set", [(w["_id"], w["who"]) for w in wants if w.get("set", "") == name])
            for name in sets
        ]

    def sub_choices() -> list:
        return [(s["id"], grading.label(s)) for s in grading.submissions(db)]

    def notices(request: Request) -> list:
        q = request.query_params
        if q.get("added"):
            n, unread = _int(q.get("added")) or 0, _int(q.get("unread")) or 0
            said = f"Added {n} card{'s' * (n != 1)}."
            return [
                (
                    "ok",
                    said
                    + (f" {unread} could not be read and are kept as written." if unread else ""),
                )
            ]
        return [("ok", DONE[q["done"]])] if q.get("done") in DONE else []

    @app.get("/grading", response_class=HTMLResponse)
    def grading_page(request: Request, owner: str = "", state: str = "", sort: str = ""):
        groups = grouped(db, refs_dir, owner, state)
        subs = [s for s, _ in groups[1:]]
        rows = sorted(((r, s) for s, items in groups for r in items), key=lambda x: x[0]["id"])
        if sort in SORTS:
            rows.sort(key=lambda x: SORTS[sort](x[0]))
        # one table a state, in the order a card moves through them; a table with no card is left out
        tables = [
            (word, [x for x in rows if x[0]["state"] == st])
            for st, word in grading.STATE_WORDS.items()
        ]
        tiles = [
            {
                "id": f"card-{r['id']}",
                "href": f"/grading/cards/{r['id']}",
                "name": r["name"] or r["line"],
                "pic": f"/refs/{r['art']}" if r["art"] else "",
                "closed": False,
                "franchise": r["franchise"],
                "q": find.grading(r, s),
            }
            for r, s in rows
        ]
        counts = {
            r["submission_id"]: r["n"]
            for r in db.all("SELECT submission_id, count(*) AS n FROM grading_cards GROUP BY 1")
        }
        return page(
            request,
            "grading.html",
            rows=[r for r, _ in rows],
            tables=[(word, got, any(s for _, s in got)) for word, got in tables if got],
            tiles=cardview.grouped(tiles),
            subs=subs,
            counts=counts,
            sub_choices=sub_choices(),
            cur_owner=owner,
            cur_state=state,
            owners=OWNERS,
            states=STATES,
            sort=sort if sort in SORTS else "",
            me=grading.ME,
            notices=notices(request),
        )

    @app.post("/grading/cards")
    async def grading_add(request: Request):
        form = await request.form()
        sub_id = _int(form.get("submission_id"))
        if sub_id is not None and not db.one("SELECT 1 FROM submissions WHERE id = ?", sub_id):
            raise pages.not_found("Submission not found", "Open Grading", "/grading")
        added, unread = grading.add_cards(
            db, str(form.get("cards") or ""), grading.owner_of(str(form.get("owner") or "")), sub_id
        )
        grading.fetch_pictures(db, refs_dir)
        return RedirectResponse(f"/grading?added={added}&unread={unread}", status_code=303)

    @app.post("/wants/{want_id}/to-submit")
    def want_to_submit(want_id: int):
        want = db.want(want_id)
        if not want:
            raise pages.not_found("Want not found", "Open Wants", "/wants")
        card_id = grading.to_submit(db, want)
        return RedirectResponse(f"/grading/cards/{card_id}?done=tosubmit", status_code=303)

    def card_page(request: Request, card: dict, error: str = "", status: int = 200):
        return _with_status(
            page(
                request,
                "grading_card.html",
                c=card,
                art=card_art(db, refs_dir, card),
                want=db.want(card["want_id"]) if card["want_id"] is not None else None,
                sub_choices=sub_choices(),
                want_choices=want_choices(),
                words=grading.STATE_WORDS,
                me=grading.ME,
                notices=[("bad", error)] if error else notices(request),
            ),
            status,
        )

    def stored(card_id: int) -> dict:
        row = db.one("SELECT * FROM grading_cards WHERE id = ?", card_id)
        if not row:
            raise pages.not_found(*GONE)
        return dict(row)

    @app.get("/grading/cards/{card_id}", response_class=HTMLResponse)
    def grading_card(request: Request, card_id: int):
        return card_page(request, stored(card_id))

    @app.post("/grading/cards/{card_id}")
    async def grading_card_save(request: Request, card_id: int):
        card = stored(card_id)
        form = dict(await request.form())
        try:
            grading.save_card(db, card_id, _int(form.get("version")) or 0, form)
        except Refused as e:
            if str(e) == grading.STALE:  # show what is stored now
                return card_page(request, stored(card_id), str(e), 409)
            echo = card | {k: form.get(k, "") for k in ("owner", "declared", "grade", "cert")}
            echo |= {k: _int(form.get(k)) for k in ("submission_id", "want_id")}
            return card_page(request, echo, str(e), 400)
        return RedirectResponse(f"/grading/cards/{card_id}?done=saved", status_code=303)

    @app.post("/grading/cards/{card_id}/delete")
    async def grading_card_delete(request: Request, card_id: int):
        stored(card_id)
        try:
            grading.delete_card(db, card_id, _int((await request.form()).get("version")) or 0)
        except Refused as e:
            return card_page(request, stored(card_id), str(e), 409)
        return RedirectResponse("/grading?done=deleted", status_code=303)

    @app.post("/grading/cards/{card_id}/owned")
    async def grading_card_owned(request: Request, card_id: int):
        stored(card_id)
        try:
            grading.move_to_owned(db, card_id, _int((await request.form()).get("version")) or 0)
        except Refused as e:
            return card_page(request, stored(card_id), str(e), 409)
        return RedirectResponse(f"/grading/cards/{card_id}?done=moved", status_code=303)

    def sub_page(request: Request, sub: dict, error: str = "", status: int = 200):
        return _with_status(
            page(
                request,
                "grading_submission.html",
                sub=sub,
                statuses=grading.STATUSES,
                notices=[("bad", error)] if error else notices(request),
            ),
            status,
        )

    @app.get("/grading/submissions/new", response_class=HTMLResponse)
    def grading_sub_new(request: Request):
        return sub_page(
            request, {"id": None, "grader": grading.GRADER, "status": grading.STATUSES[0]}
        )

    @app.get("/grading/submissions/{sub_id}", response_class=HTMLResponse)
    def grading_sub(request: Request, sub_id: int):
        row = db.one("SELECT * FROM submissions WHERE id = ?", sub_id)
        if not row:
            raise pages.not_found("Submission not found", "Open Grading", "/grading")
        return sub_page(request, dict(row))

    @app.post("/grading/submissions")
    async def grading_sub_save(request: Request):
        form = dict(await request.form())
        sub_id = _int(form.get("id"))
        try:
            grading.save_submission(db, form, sub_id, _int(form.get("version")))
        except Refused as e:
            if str(e) == grading.STALE and sub_id is not None:
                row = db.one("SELECT * FROM submissions WHERE id = ?", sub_id)
                if row:
                    return sub_page(request, dict(row), str(e), 409)
            return sub_page(request, form | {"id": sub_id}, str(e), 400)
        return RedirectResponse("/grading?done=submission", status_code=303)


def _with_status(resp: HTMLResponse, status: int) -> HTMLResponse:
    resp.status_code = status
    return resp
