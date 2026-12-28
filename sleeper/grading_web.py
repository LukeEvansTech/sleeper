"""The Grading pages: cards away being graded, a table for each state, and the forms that change them."""

from __future__ import annotations

import re
import secrets
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fieldkit import api, pages

from . import cards as cardview
from . import checklists, find, grading, photos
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
LAST_ADDED = "submission_added"  # kv: the number of the last form that added a submission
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
HELD_CHOICES = [("none", "To find"), ("submit", "To submit"), ("grading", "In grading")]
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
    # a copy linked to no want counts for the wants that name its card, as the sub-sets count it
    states = {grading.STATE_WORDS[x]: x for x in order}
    if copies := checklists.loose(db):
        for w in db.wants():
            if word := copies.get(checklists.key(w) or ("", "")):
                state = states[next(k for k, v in checklists.WORDS.items() if v == word)]
                best[w["_id"]] = max(best.get(w["_id"], state), state, key=order.index)
    have = {k: grading.STATE_WORDS[v] for k, v in best.items()}
    if keep in HELD:
        wants = [w for w in wants if HELD[keep](have.get(w["_id"], ""))]
    return have, wants


def lacking(db: DB) -> list[dict]:
    """The cards I have neither raw nor graded: every want with no copy, a paused one too, and
    the other cards, shaped as wants, of each sub-set with a card on Wanted. A sub-set with none is
    not one I am after, whatever I hold of it."""
    wants, owned = db.wants(), db.owned()
    copies = checklists.loose(db, include_returned=True)
    returned = {
        row["want_id"]
        for row in db.all(
            "SELECT want_id FROM grading_cards WHERE owner=? AND state=? AND want_id IS NOT NULL",
            grading.ME,
            grading.RETURNED,
        )
    }
    have = held(db, [])[0]
    named = {checklists.key(w) for w in wants}
    after = {checklists.key(w) for w in wants if w["_id"] not in owned}
    out = []
    for w in wants:
        key = checklists.key(w)
        if w["_id"] in returned or key in copies or checklists.mark(w["_id"], have, owned):
            continue
        if key and key[0] != str(w.get("set") or "").upper():
            w = {**w, "_print_set": key[0]}
        out.append(w)
    series: dict[str, str] = {}  # a franchise's sub-sets all go under its main set, FIN or TLA
    for sub in checklists.load():
        main = series.setdefault(sub["franchise"], sub["cards"][0]["set"])
        cards = {(c["set"].upper(), c["n"].lower()): c for c in sub["cards"]}
        for k, c in cards.items() if after & cards.keys() else ():
            if k not in named and k not in copies:
                who = f"{c['name']} {c['set']} #{c['n']}"
                refs = [checklists.art_name(c.get("img", ""))]
                out.append(
                    {"set": main, "_print_set": k[0], "who": who, "sub": sub["title"], "refs": refs}
                )
    return out


def by_copy(wants: list[dict], have: dict[int, str]) -> list:
    """Open wants in the phone's three parts, preserving the chosen set and card order."""
    groups = []
    for key, label in HELD_CHOICES:
        sets: dict[str, list] = {}
        for w in wants:
            if HELD[key](have.get(w["_id"], "")):
                sets.setdefault(w.get("set") or "No set", []).append(w)
        if sets:
            groups.append((label, sum(map(len, sets.values())), list(sets.items())))
    return groups


def keep(db: DB, rows: list[dict], key: str) -> list[dict]:
    """Listings of the cards with that much in hand (a key of HELD); all of them for another."""
    if key not in HELD:
        return rows
    have = held(db, [])[0]
    return [r for r in rows if HELD[key](have.get(r["want_id"], ""))]


def _field(name: str, label: str, value: Any = "", kind: str = "text", **more: Any) -> dict:
    """One field of a form the phone draws."""
    value = "" if value is None else str(value)
    return {"name": name, "label": label, "value": value, "kind": kind} | more


def submission_form(sub: dict | None) -> dict:
    """The submission page's form for the phone. ``seen`` comes back with the save."""
    s = sub or {"grader": grading.GRADER, "status": grading.STATUSES[0]}
    return {
        "title": grading.label(s) if sub else "New submission",
        "submit_label": "Save",
        # a new one gets a number of its own, so a save sent again after a lost answer is refused
        "seen": str(sub["version"] if sub else secrets.randbelow(10**18)),
        "groups": [
            {
                "title": None,
                "note": None,
                "fields": [
                    _field("grader", "Grader", s["grader"]),
                    _field("ref", "Submission number", s.get("ref")),
                    _field("service", "Service level", s.get("service")),
                    _field(
                        "status",
                        "Status",
                        s["status"],
                        "choice",
                        required=True,
                        choices=list(grading.STATUSES),
                    ),
                    _field("sent_on", "Sent", s.get("sent_on"), placeholder="2026-12-24"),
                    _field("cost", "Cost", s.get("cost"), "decimal"),
                    _field("notes", "Notes", s.get("notes"), "long"),
                ],
            }
        ],
    }


def card_form(db: DB, card: dict) -> dict:
    """The card page's form for the phone, without its want: too many to pick from there."""
    subs = [{"value": str(s["id"]), "label": grading.label(s)} for s in grading.submissions(db)]
    return {
        "title": card["name"] or "Card not read",
        "submit_label": "Save",
        "seen": str(card["version"]),
        "groups": [
            {
                "title": None,
                "note": None,
                "fields": [
                    _field(
                        "submission_id",
                        "Submission",
                        card["submission_id"],
                        "choice",
                        choices=subs,
                        help="A card to submit is in grading once it is in a submission.",
                    ),
                    _field("grade", "Grade", card["grade"]),
                    _field("cert", "Cert number", card["cert"]),
                    _field("declared", "Declared value", card["declared"], "decimal"),
                    _field(
                        "owner",
                        "Owner",
                        card["owner"],
                        help="me for your own cards, else whose card it is.",
                    ),
                    _field(
                        "returned",
                        "Returned ungraded",
                        "on" if card["state"] == grading.RETURNED else "",
                        "check",
                    ),
                ],
            }
        ],
    }


async def sent(request: Request, form: dict) -> dict[str, str]:
    """What the phone typed into ``form``: its own fields as text, and nothing else."""
    try:
        body = await request.json()
    except ValueError:
        body = None
    names = {f["name"] for g in form["groups"] for f in g["fields"]} | {"seen"}
    if not isinstance(body, dict) or not all(
        k in names and isinstance(v, str) for k, v in body.items()
    ):
        raise api.Problem(400, "Send the fields of the form as text.")
    ids = (body.get("seen"), body.get("submission_id"))
    if any(v and not re.fullmatch(r"[0-9]{1,18}", v) for v in ids) or any(
        re.search("[\ud800-\udfff]", v) for v in body.values()  # half a character
    ):
        raise api.Problem(400, "The form holds a value that cannot be saved.")
    return body


def add_phone_routes(app: FastAPI, db: DB) -> None:
    """The submission and card forms of the Grading pages, for the phone."""

    def stored(table: str, row_id: int) -> dict:
        row = db.one(f"SELECT * FROM {table} WHERE id = ?", row_id) if 0 < row_id < 2**63 else None
        if not row:
            raise api.Problem(404, "This is no longer in Grading.")
        return dict(row)

    def refused(error: Refused, newest: Callable[[], dict]) -> JSONResponse:
        """A stale save carries the form again, so what was typed is kept over the newest copy."""
        if str(error) != grading.STALE:
            return JSONResponse({"error": str(error)}, status_code=400)
        return JSONResponse({"error": str(error), "form": newest()}, status_code=409)

    @app.get("/api/v1/grading/submissions/form")
    def new_submission_form() -> dict:
        return submission_form(None)

    @app.get("/api/v1/grading/submissions/{sub_id}/form")
    def change_submission_form(sub_id: int) -> dict:
        return submission_form(stored("submissions", sub_id))

    @app.post("/api/v1/grading/submissions", status_code=201)
    async def add_submission(request: Request):
        form = await sent(request, submission_form(None))
        if form.get("seen") and form["seen"] == db.get(LAST_ADDED, ""):
            raise api.Problem(409, "This submission was already added. Close the form to see it.")
        try:
            grading.save_submission(db, form, None, None)
        except Refused as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        db.put(LAST_ADDED, form.get("seen", ""))
        return {"message": "Submission added."}

    @app.post("/api/v1/grading/submissions/{sub_id}")
    async def change_submission(request: Request, sub_id: int):
        form = await sent(request, submission_form(stored("submissions", sub_id)))
        try:
            grading.save_submission(db, form, sub_id, _int(form.get("seen")))
        except Refused as e:
            return refused(e, lambda: submission_form(stored("submissions", sub_id)))
        return {"message": DONE["submission"]}

    @app.get("/api/v1/grading/cards/{card_id}/form")
    def change_card_form(card_id: int) -> dict:
        return card_form(db, stored("grading_cards", card_id))

    @app.post("/api/v1/grading/cards/{card_id}")
    async def change_card(request: Request, card_id: int):
        card = stored("grading_cards", card_id)
        form = await sent(request, card_form(db, card))
        try:
            # the want is not on the phone's form, so it stays as it is, unless it was deleted
            want = card["want_id"] if db.want(card["want_id"] or 0) else None
            grading.save_card(db, card_id, _int(form.get("seen")) or 0, form | {"want_id": want})
        except Refused as e:
            return refused(e, lambda: card_form(db, stored("grading_cards", card_id)))
        return {"message": DONE["saved"]}


def add_routes(app: FastAPI, db: DB, refs_dir: Path, page: Callable[..., HTMLResponse]) -> None:
    add_phone_routes(app, db)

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
    def grading_page(
        request: Request, owner: str = "", state: str = "", sort: str = "", q: str = ""
    ):
        groups = grouped(db, refs_dir, owner, state)
        subs = [s for s, _ in groups[1:]]
        rows = sorted(
            ((r, s) for s, items in groups for r in items if find.matches(q, find.grading(r, s))),
            key=lambda x: x[0]["id"],
        )
        if sort in SORTS:
            rows.sort(key=lambda x: SORTS[sort](x[0]))
        # one table a state, in the order a card moves through them; one with no card is not drawn.
        # A search never drops a column, which would move the table's sorting to another.
        sent = {r["state"] for s, items in groups if s for r in items}
        tables = [
            (word, [x for x in rows if x[0]["state"] == st], st in sent)
            for st, word in grading.STATE_WORDS.items()
        ]
        tiles = [
            {
                "id": f"card-{r['id']}",
                "href": f"/grading/cards/{r['id']}",
                "name": r["name"] or r["line"],
                "pic": f"/small/{r['art']}" if r["art"] else "",
                "full": f"/refs/{r['art']}" if r["art"] else "",
                "closed": False,
                "franchise": r["franchise"],
            }
            for r, _ in rows
        ]
        counts = {
            r["submission_id"]: r["n"]
            for r in db.all("SELECT submission_id, count(*) AS n FROM grading_cards GROUP BY 1")
        }
        return page(
            request,
            "grading.html",
            rows=[r for r, _ in rows],
            tables=tables,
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
        await run_in_threadpool(grading.fetch_pictures, db, refs_dir, added)
        return RedirectResponse(f"/grading?added={len(added)}&unread={unread}", status_code=303)

    @app.post("/wants/{want_id}/to-submit")
    def want_to_submit(want_id: int):
        want = db.want(want_id)
        if not want:
            raise pages.not_found("Want not found", "Open Wanted", "/wants")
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
        if not 0 < card_id < 2**63:
            raise pages.not_found(*GONE)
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
            echo["returned"] = bool(form.get("returned"))  # its state stays what is stored
            return card_page(request, echo, str(e), 400)
        return RedirectResponse(f"/grading/cards/{card_id}?done=saved", status_code=303)

    @app.get("/grading/cards/{card_id}/delete", response_class=HTMLResponse)
    def confirm_card_delete(request: Request, card_id: int):
        card = stored(card_id)
        seen = request.query_params.get("version")
        if seen is not None and seen != str(card["version"]):
            return card_page(request, card, grading.STALE, 409)
        return page(request, "delete.html", card=card)

    @app.post("/grading/cards/{card_id}/delete")
    async def grading_card_delete(request: Request, card_id: int):
        card = stored(card_id)
        form = await request.form()
        if form.get("confirmed") != "delete":
            return card_page(request, card, "Confirm deletion on the card’s Delete page.", 409)
        try:
            grading.delete_card(db, card_id, _int(form.get("version")) or 0)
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
