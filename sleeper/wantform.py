"""The want form: its words, the one check that turns it into a want, and the one save path.

The web page (want_form.html) and the phone (GET /api/v1/wants/form, POST /api/v1/wants) both read
this, so the two never word a field or refuse a want differently.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import re
import sqlite3
from collections.abc import Callable

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fieldkit import api, pages
from fieldkit.db import fingerprint, matches_fingerprint

from . import cardtrader, catalogue, health, match, sweep
from .config import Settings
from .db import DB

BUCKETS = ("1", "2", "3", "any")
TITLE = "Add a card to watch"
SUBMIT = "Save changes"
EBAY = "eBay search"
PSA_CEILING = "PSA 10 ceiling (USD, landed)"
RAW_CEILING = "Raw ceiling (USD, landed)"
ADDED = "Want added."
FORM_KEYS = set(
    "set who q rawq need id max rawmax refs cards notes skip raw pokemon_finish".split()
)
POKEMON_FINISHES = list(catalogue.POKEMON_FINISHES.values())
PAUSE_MAX = 3650  # days

FIELDS: dict[str, dict] = {
    "who": {"label": "Card name", "placeholder": "Vegito SPR signature", "required": True},
    "set": {
        "label": "Set or game tag",
        "placeholder": "DBS, FIN, FMA, EVA, CSM, AOT…",
        "help": "FMA, EVA, CSM and AOT build Union Arena searches from the card name. "
        "Anything else needs a search below.",
        "required": True,
    },
    "q": {"label": "eBay search for PSA 10s", "placeholder": "vegito bt7-118 psa 10"},
    "rawq": {"label": "eBay search for raw copies", "placeholder": "optional"},
    "id": {"label": "Title must match (regex)", "placeholder": "bt7-118|vegito"},
    "need": {"label": "Title must also match (regex)", "placeholder": "optional"},
    # the page has always labelled the last box "any★" (the star filter on "any")
    **{
        f"{p}_{b}": {"label": f"{b}★", "kind": "decimal"}
        for p in ("max", "rawmax")
        for b in BUCKETS
    },
    "cards": {"label": "Card numbers", "placeholder": "011, 012 (1★, 2★)"},
    "notes": {"label": "Notes"},
    "slab_only": {"label": "Graded only (no raw copies)", "kind": "check"},
    "enabled": {"label": "Watching", "kind": "check", "value": "on"},
}
# The page's sections in order; a null title is a section with no heading of its own.
GROUPS: list[tuple[str | None, tuple[str, ...]]] = [
    (None, ("who", "set")),
    (EBAY, ("q", "rawq", "id", "need")),
    (PSA_CEILING, tuple(f"max_{b}" for b in BUCKETS)),
    (RAW_CEILING, tuple(f"rawmax_{b}" for b in BUCKETS)),
    (None, ("cards",)),
    (None, ("notes", "slab_only", "enabled")),
]


class FormError(ValueError):
    """A refusal, naming the one field at fault when there is one."""

    def __init__(self, text: str, field: str | None = None):
        super().__init__(text)
        self.field = field


def set_of(v) -> set[str]:
    return {str(x) for x in v} if isinstance(v, list) else set()


def boxless(spec: dict, key: str) -> dict:
    """The ceilings with no box on the form, a grade's ("g9") or no star's ("-"): Advanced shows
    them, and a save keeps them as the spec has them."""
    held = spec.get(key)
    return {k: v for k, v in held.items() if k not in BUCKETS} if isinstance(held, dict) else {}


def spec_from_form(form: dict) -> dict:
    """Build a want from the form; the Advanced JSON box carries every other key."""
    try:
        spec = json.loads(form.get("extra") or "{}")
    except json.JSONDecodeError as e:
        raise ValueError(f"Advanced JSON is not valid JSON: {e}") from e
    if not isinstance(spec, dict):
        raise ValueError("Advanced JSON must be an object")
    if "cardtrader" in spec and (
        not cardtrader.integer(spec["cardtrader"]) or spec["cardtrader"] <= 0
    ):
        raise FormError("Enter the CardTrader blueprint ID as a positive whole number.")
    for key in ("set", "who", "q", "rawq", "need", "id", "cards", "notes"):
        v = str(form.get(key, "")).strip()
        if v:
            spec[key] = v
        else:
            spec.pop(key, None)
    missing = [k for k in ("who", "set") if not spec.get(k)]
    if missing:
        raise FormError("Card name and set are required", missing[0] if len(missing) == 1 else None)
    if "pokemon_finish" in form:
        finish = form["pokemon_finish"]
        if finish and finish not in POKEMON_FINISHES:
            raise FormError("Choose a Pokémon finish.")
        if finish and spec["set"] == "PKM":
            spec["pokemon_finish"] = finish
        else:
            spec.pop("pokemon_finish", None)
    if form.get("slab_only") == "on":
        spec["raw"] = False  # match.searches leaves the raw search out
    else:
        spec.pop("raw", None)
    for key in ("need", "id"):
        if spec.get(key):
            try:
                re.compile(spec[key])
            except re.error as e:
                raise FormError(f"'{key}' is not a valid regular expression: {e}", key) from e
    if isinstance(spec.get("pop"), dict) and spec["pop"].get("row"):
        try:
            re.compile(spec["pop"]["row"])
        except re.error as e:
            raise ValueError(f"pop.row is not a valid regular expression: {e}") from e
    for key, prefix in (("max", "max_"), ("rawmax", "rawmax_")):
        vals = boxless(spec, key)
        if not all(type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in vals.values()):
            raise ValueError("A ceiling in Advanced JSON must be a number of zero or more")
        for b in BUCKETS:
            raw = str(form.get(prefix + b, "")).strip().lstrip("$").replace(",", "")
            if raw:
                try:
                    vals[b] = float(raw)
                except ValueError as e:
                    raise FormError(f"Ceiling '{raw}' is not a number", prefix + b) from e
                if not math.isfinite(vals[b]) or vals[b] < 0:
                    raise FormError(f"Ceiling '{raw}' must be a number of zero or more", prefix + b)
        if vals:
            spec[key] = vals
        else:
            spec.pop(key, None)
    refs = [r.strip() for r in str(form.get("refs", "")).split(",") if r.strip()]
    if refs:
        spec["refs"] = refs
    else:
        spec.pop("refs", None)
    every, keep = form.get("art_all") or [], set(form.get("keep") or [])
    # Exclusions for art not on the form (its file is missing just now) are kept as they were.
    prev = set(form.get("prev_skip") or []) | set_of(spec.get("skip"))
    skip = [a for a in sorted(prev) if a not in every]
    skip += [a for a in every if a not in keep]
    if skip:
        spec["skip"] = skip
    else:
        spec.pop("skip", None)
    if spec.get("set") not in match.UA_SETS and not spec.get("q"):
        raise FormError("Cards outside Union Arena need an eBay search (PSA 10 query)", "q")
    days = str(form.get("pause_days", "")).strip()
    if days:
        if not days.isdigit() or not 0 < int(days) <= PAUSE_MAX:
            raise FormError(f"Pause for a whole number of days, 1 to {PAUSE_MAX}", "pause_days")
        today = dt.datetime.now(dt.timezone.utc).date()  # the sweep compares in UTC too
        spec["resume"] = (today + dt.timedelta(days=int(days))).isoformat()
    elif form.get("enabled") == "on":
        spec.pop("resume", None)  # ticked Watching: the pause is over now
    return spec


def save(db: DB, spec: dict, want_id: int | None, enabled: bool) -> int:
    """Store a want from the form and make its listings be judged again."""
    new_id = db.save_want(spec, want_id, enabled=enabled)
    # Its refs may have changed: photo verdicts are judged again on the next sweep.
    saved = db.want(new_id)
    fam = match.comp_id(saved) if saved else new_id
    family = [x["_id"] for x in db.wants() if match.comp_id(x) == fam]
    for fid in family or [new_id]:  # a sibling's photo may now belong to this print, or not
        db.run("UPDATE listings SET art = NULL WHERE want_id = ?", fid)
    if saved:
        sweep.retire_unsearched(db, saved)
    return new_id


def advanced(w: dict) -> str:
    """Settings without a dedicated field in the web editor."""
    extra = {k: v for k, v in w.items() if k not in FORM_KEYS and not k.startswith("_")}
    extra |= {key: held for key in ("max", "rawmax") if (held := boxless(w, key))}
    return json.dumps(extra, indent=1, ensure_ascii=False)


def revision(want: dict) -> str:
    """Identify the card, settings and ownership displayed on the edit page."""
    spec = {key: value for key, value in want.items() if not key.startswith("_")}
    state = (want["_id"], spec, bool(want["_enabled"]), want["_owned"])
    return fingerprint(json.dumps(state, sort_keys=True))


def set_raw(db: DB, want_id: int, on: bool, version: str | None = None) -> str:
    """Change only the raw switch. Keep searches and ceilings for when it is turned back on."""
    with db.tx() as c:
        c.execute("BEGIN IMMEDIATE")
        w = db.read_want(c, want_id)
        if not w:
            return "missing"
        if w["_owned"] or (
            version is not None and not matches_fingerprint(c, version, revision(w))
        ):
            return "changed"
        change = "json_remove(spec, '$.raw')" if on else "json_set(spec, '$.raw', json('false'))"
        c.execute(
            f"UPDATE wants SET spec = {change}, updated = datetime('now') WHERE id = ?",  # nosec B608
            (want_id,),
        )
        if not on:
            # All sources, including already collected CardTrader offers. Keep graded rows live.
            c.execute(
                "UPDATE listings SET active = 0 WHERE want_id = ? AND kind = 'raw'", (want_id,)
            )
    return "saved"


def deletion(c: sqlite3.Connection, want_id: int) -> dict | None:
    """Show exactly what deletion takes. A sibling print keeps the family's sale prices."""
    if not 0 < want_id < 2**63:
        return None
    row = c.execute("SELECT * FROM wants WHERE id = ?", (want_id,)).fetchone()
    if row is None:
        return None
    want = json.loads(row["spec"]) | {"_id": want_id}
    used = {
        match.comp_id(json.loads(r["spec"]) | {"_id": r["id"]})
        for r in c.execute("SELECT id, spec FROM wants WHERE id != ?", (want_id,))
    }
    orphans = sorted({want_id, match.comp_id(want)} - used)

    def records(sql, *args):
        # Only fixed-size digests of the affected rows are held, never listing descriptions.
        return [fingerprint(json.dumps(tuple(r))) for r in c.execute(sql, args)]

    owned = DB.holding(c, want_id)
    listings = records("SELECT * FROM listings WHERE want_id = ? ORDER BY item_id, kind", want_id)
    alerts = records(
        "SELECT a.* FROM alerts a JOIN listings l USING(item_id, kind)"
        " WHERE l.want_id = ? ORDER BY a.item_id, a.kind",
        want_id,
    )
    sales = []
    for cid in orphans:
        sales.extend(records("SELECT * FROM sold WHERE want_id = ? ORDER BY item_id", cid))
    return {
        "id": want_id,
        "who": want.get("who") or "this want",
        "set": want.get("set"),
        "cards": want.get("cards"),
        "version": revision(want | {"_enabled": row["enabled"], "_owned": owned}),
        "q": want.get("q"),
        "rawq": want.get("rawq"),
        "owned": owned,
        "listings": len(listings),
        "alerts": len(alerts),
        "sales": len(sales),
        "orphans": orphans,
        "proof": fingerprint(json.dumps((tuple(row), owned, listings, alerts, sales, orphans))),
    }


def remove_want(db: DB, want_id: int, proof: str | None = None) -> str:
    """The web page confirms the displayed records. The phone retains its own confirmation."""
    with db.tx() as c:
        c.execute("BEGIN IMMEDIATE")
        current = deletion(c, want_id)
        if not current:
            return "missing"
        # A phone confirms removal of a want, never removal of an owned card.
        if proof is None and current["owned"]:
            return "owned"
        if proof is not None and not matches_fingerprint(c, proof, current["proof"]):
            return "changed"
        c.execute(
            "DELETE FROM alerts WHERE (item_id, kind) IN "
            "(SELECT item_id, kind FROM listings WHERE want_id = ?)",
            (want_id,),
        )
        c.execute("DELETE FROM listings WHERE want_id = ?", (want_id,))
        c.execute("DELETE FROM owned WHERE want_id = ?", (want_id,))
        c.execute("DELETE FROM wants WHERE id = ?", (want_id,))
        for cid in current["orphans"]:
            c.execute("DELETE FROM sold WHERE want_id = ?", (cid,))
    return "deleted"


def phone_form() -> dict:
    """The new-want form as the phone draws it: the page's fields, words and defaults."""

    def field(name: str) -> dict:
        f = FIELDS[name]
        return {
            "name": name,
            "label": f["label"],
            "kind": f.get("kind", "text"),
            "value": f.get("value", ""),
            "placeholder": f.get("placeholder"),
            "help": f.get("help"),
            "required": f.get("required", False),
        }

    return {
        "title": TITLE,
        "groups": [
            {"title": t, "note": None, "fields": [field(n) for n in names]} for t, names in GROUPS
        ],
        "submit_label": SUBMIT,
    }


def refused(text: str, field: str | None = None) -> JSONResponse:
    return JSONResponse({"error": text, "field": field}, status_code=400)


def add_routes(
    app: FastAPI,
    db: DB,
    s: Settings,
    page: Callable[..., HTMLResponse],
    editor: Callable[..., HTMLResponse],
) -> None:
    @app.post("/wants/{want_id}/raw")
    def want_raw(request: Request, want_id: int, raw: str = Form(), version: str = Form()):
        if raw not in ("on", "off"):
            raise HTTPException(400, "Choose graded only or raw copies too")
        result = set_raw(db, want_id, raw == "on", version)
        if result == "missing":
            raise pages.not_found("Want not found", "Open Wanted", "/wants")
        if result == "changed":
            w = db.want(want_id)
            if not w:
                raise pages.not_found("Want not found", "Open Wanted", "/wants")
            response = editor(request, w, stale=True)
            response.status_code = 409
            return response
        query = request.query_params
        # A raw-only filter would leave a newly graded-only card looking empty.
        kind = "" if raw == "off" and query.get("kind") == "raw" else query.get("kind")
        return RedirectResponse(pages.href("/", query, want=want_id, kind=kind), status_code=303)

    @app.get("/wants/{want_id}/explain")
    def want_explained(want_id: int):
        """A search puts itself in the address, so a reload asks for this without running it."""
        return RedirectResponse(f"/?want={want_id}&show=all", status_code=303)

    @app.post("/wants/{want_id}/explain", response_class=HTMLResponse)
    def want_explain(request: Request, want_id: int):
        w = db.want(want_id)
        if not w:
            raise pages.not_found("Want not found", "Open Wanted", "/wants")
        result = health.check_searches(db, s, w) if s.ebay_api and not w["_owned"] else None
        response = page(request, "explain.html", w=w, result=result)
        if result is None:
            response.status_code = 409 if w["_owned"] else 503
        return response

    def confirmation(request: Request, want_id: int, seen: str | None):
        with db.tx() as c:
            c.execute("BEGIN")
            target = deletion(c, want_id)
        if target is None:
            raise pages.not_found("Want not found", "Open Wanted", "/wants")
        stale = seen is not None and seen != target["version"]
        response = page(request, "delete.html", target=target, stale=stale)
        if stale or request.method == "POST":
            response.status_code = 409
        return response

    @app.get("/wants/{want_id}/delete", response_class=HTMLResponse)
    def confirm_deletion(request: Request, want_id: int):
        return confirmation(request, want_id, request.query_params.get("version"))

    @app.post("/wants/{want_id}/delete")
    def want_delete(request: Request, want_id: int, proof: str = Form(""), version: str = Form("")):
        result = remove_want(db, want_id, proof)
        if result == "missing":
            raise pages.not_found("Want not found", "Open Wanted", "/wants")
        if result == "changed":
            return confirmation(request, want_id, version)
        return RedirectResponse("/wants", status_code=303)

    @app.get("/api/v1/wants/form")
    def want_form() -> dict:
        return phone_form()

    @app.delete("/api/v1/wants/{want_id}")
    def delete(want_id: int):
        """Stop watching a card: the want, its listings and their alerts go."""
        gone = db.want(want_id)
        result = remove_want(db, want_id) if gone else "missing"
        if gone is None or result == "missing":
            raise api.Problem(404, "no such want")
        if result == "owned":
            raise api.Problem(409, "The card is now in Owned. Nothing was deleted.")
        return {"message": f"Removed {gone.get('who') or 'the want'}."}

    @app.post("/api/v1/wants/{want_id}/raw")
    async def raw_copies(want_id: int, request: Request) -> dict:
        """Graded only, or raw copies too. Body: {"raw": false} for graded only."""
        try:
            body = await request.json()
        except ValueError:
            body = None
        on = body.get("raw") if isinstance(body, dict) else None
        if not isinstance(on, bool):
            raise api.Problem(400, 'send {"raw": true} or {"raw": false} as JSON')
        result = set_raw(db, want_id, on)
        if result == "missing":
            raise api.Problem(404, "no such want")
        if result == "changed":
            raise api.Problem(409, "The card is now in Owned. Nothing was changed.")
        return {
            "raw": on,
            "message": "Raw copies too." if on else "Graded only: raw copies are off.",
        }

    @app.post("/api/v1/wants", status_code=201)
    async def want_add(request: Request):
        """Add a want from the phone. Body: the form's field names to strings, as a browser posts
        them; a missing name is an empty field or an unticked box."""
        try:
            body = await request.json()
        except ValueError:
            return refused("The body must be a JSON object.")
        if not isinstance(body, dict):
            return refused("The body must be a JSON object.")
        for name, value in body.items():
            if name == "_id":
                return refused("This adds a new want; change an existing want on its page.")
            if name not in FIELDS:
                return refused(f"Unknown field: {name}.")
            if not isinstance(value, str):
                return refused(f"{FIELDS[name]['label']} must be text.", name)
        try:
            spec = spec_from_form(body)
        except FormError as e:
            return refused(str(e), e.field)
        except ValueError as e:
            return refused(str(e))
        new_id = save(db, spec, None, enabled=body.get("enabled") == "on")
        return JSONResponse({"id": new_id, "message": ADDED}, status_code=201)
