"""Catalogue and Collectr pages. Confirmation posts only identify a server-side choice."""

from __future__ import annotations

import csv
import secrets
import sqlite3
from collections import Counter
from collections.abc import Callable
from urllib.parse import urlencode

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fieldkit import api

from . import catalogue, catalogue_quota, collectr, grading, owned, pokemon_sources
from .config import Settings
from .db import DB

SOURCE_ERRORS = pokemon_sources.ERRORS
STALE = "The collection changed or this preview expired. Start again to see the current records."
PREVIEW = 1800
UNFINISHED = "The catalogue could not complete this search. Check the terms or try again later."
LIMITED = (
    "Showing matches from the first 100 PokeWallet results. Add the collector number to narrow "
    "the search."
)
ADDED = {
    "want": "Added to Wanted.",
    "own": "Added to Owned.",
    "submit": "Added to Grading, to submit.",
}


def valid(c: sqlite3.Connection, key: str) -> bool:
    """Recheck the confirmation token after fetching art and taking the write lock."""
    return bool(
        c.execute(
            "SELECT 1 FROM catalogue_cache WHERE key=? AND expires>unixepoch()", (key,)
        ).fetchone()
    )


def add_routes(app: FastAPI, db: DB, settings: Settings, page: Callable) -> None:
    wallet_key = settings.pokewallet_key
    sources = [("auto", "Automatic"), ("tcgdex", "TCGdex")]
    if wallet_key:
        sources.append(("wallet", "PokeWallet"))
    sources.append(("data", "Pokémon TCG Data"))

    def reference(row: dict) -> str:
        art = (
            pokemon_sources.artwork(db, wallet_key, row["image_id"])
            if row.get("image_id")
            else None
        )
        return catalogue.reference(row, settings.refs_dir, art)

    def problem(request: Request, message: str, status: int = 400):
        resp = page(request, "catalogue_error.html", message=message)
        resp.status_code = status
        return resp

    def exhausted(request: Request, exc: catalogue_quota.Limited, explanation: str = ""):
        resp = problem(request, f"{exc} {explanation}".strip(), 429)
        resp.headers.update(exc.headers)
        return resp

    def searched(  # pylint: disable=too-many-arguments
        *, game: str, name: str, code: str, no: str, lang: str, source: str = "auto", start: int = 0
    ) -> tuple[list[dict], bool]:
        """The printings a search finds, or api.Problem in the page's words."""
        if start < 0 or start > 10000:
            raise api.Problem(400, "Check the page number.")
        if source not in dict(sources):
            raise api.Problem(400, "This source is unavailable. Choose another catalogue.")
        if game == "pokemon" and any((name, code, no)):
            if source == "data" and (lang != "en" or not code):
                raise api.Problem(400, "Pokémon TCG Data needs an exact English set name or code.")
            if source == "wallet" and (
                lang not in pokemon_sources.WALLET_LANGS or not (name or no)
            ):
                raise api.Problem(400, "PokeWallet needs a name or number and English or Japanese.")
        try:
            return pokemon_sources.search(db, wallet_key, source, game, name, code, no, lang, start)
        except catalogue_quota.Limited:
            raise
        except SOURCE_ERRORS as exc:
            raise api.Problem(502, UNFINISHED) from exc

    def chosen(token: str, index: int) -> tuple[dict, dict, list[dict], str, str]:
        """(printing, the fields of its want, wants already naming it, version, why its art must wait)"""
        rows = catalogue.recall(db, "search:" + token)
        if not rows or not 0 <= index < len(rows):
            raise api.Problem(409, STALE)
        try:
            row = catalogue.details(db, rows[index])
            fields = catalogue.spec(row)
        except SOURCE_ERRORS as exc:
            raise api.Problem(502, "Could not verify this printing. Try again later.") from exc
        with db.tx() as c:
            c.execute("BEGIN")
            wants, version = collectr.snapshot(c)
        art_wait = ""
        if row.get("image_id"):
            pause = catalogue_quota.status(db, "pokewallet").message
            if pause and not catalogue.recall(db, "wallet:art:" + row["image_id"]):
                art_wait = pause
        return row, fields, catalogue.matching(wants, row), version, art_wait

    def offer(row: dict, version: str) -> str:
        """The one-use token that lets this printing be added."""
        key = secrets.token_hex(16)
        catalogue.remember(db, "print:" + key, [row, version], PREVIEW)
        return key

    @app.get("/catalogue")
    def lookup(
        request: Request,
        game: str = "pokemon",
        name: str = "",
        code: str = "",
        no: str = "",
        lang: str = "en",
        source: str = "auto",
        start: int = 0,
    ):
        name, code, no = name.strip(), code.strip(), no.strip()
        try:
            result, limited = searched(
                game=game, name=name, code=code, no=no, lang=lang, source=source, start=start
            )
        except catalogue_quota.Limited as exc:
            return exhausted(request, exc, "You can still search TCGdex or use cached results.")
        except api.Problem as exc:
            return problem(request, exc.error, exc.status)
        rows = result[start : start + catalogue.LIMIT]
        token = secrets.token_hex(16)
        if rows:
            catalogue.remember(db, "search:" + token, rows, PREVIEW)
        return page(
            request,
            "catalogue.html",
            games=catalogue.GAMES,
            source=source,
            sources=sources,
            limited=limited,
            wallet=bool(wallet_key),
            quotas=[
                catalogue_quota.status(db, k)
                for k in catalogue.KEYED_HOSTS
                if getattr(settings, k + "_key")
            ],
            langs=list(catalogue.LANGS.items()),
            game=game,
            term=name,
            code=code,
            no=no,
            lang=lang,
            rows=rows,
            token=token,
            more=len(result) > start + len(rows),
            start=start,
            limit=catalogue.LIMIT,
            query=urlencode({k: v for k, v in request.query_params.items() if k != "start"}),
        )

    @app.get("/catalogue/art/{token}/{index}")
    def art_preview(token: str, index: int):
        rows = catalogue.recall(db, "search:" + token)
        if not rows or not 0 <= index < len(rows) or not rows[index].get("image_id"):
            return Response(status_code=404)
        try:
            jpeg = pokemon_sources.artwork(db, wallet_key, rows[index]["image_id"])
        except catalogue_quota.Limited as exc:
            return Response(status_code=429, headers=exc.headers)
        except SOURCE_ERRORS:
            return Response(status_code=502)
        return Response(
            jpeg, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=1800"}
        )

    @app.get("/catalogue/print/{token}/{index}")
    def detail(request: Request, token: str, index: int, compare: bool = False):
        try:
            row, fields, hits, version, art_wait = chosen(token, index)
        except api.Problem as exc:
            return problem(request, exc.error, exc.status)
        can_compare = bool(settings.justtcg_key and fields.get("tcgplayer"))
        quotes = None
        comparison_wait = ""
        if can_compare and compare:
            try:
                quotes = catalogue.just_quotes(db, settings.justtcg_key, fields["tcgplayer"])
            except catalogue_quota.Limited as exc:
                comparison_wait = str(exc)
            except SOURCE_ERRORS:
                pass
        return page(
            request,
            "catalogue_print.html",
            row=row,
            fields=fields,
            art=picture(row, token, index),
            hits=hits,
            can_compare=can_compare,
            compare=compare,
            just_quotes=quotes,
            comparison_wait=comparison_wait,
            art_wait=art_wait,
            token="" if hits or art_wait else offer(row, version),
            grades=owned.OWN["grades"],
        )

    def store(token: str, action: str, grade: str) -> str:
        """Add the printing a token offers to Wanted, Owned or Grading; the page it is now on."""
        key = "print:" + token
        cached = catalogue.recall(db, key)
        if not cached:
            raise api.Problem(409, STALE)
        if action not in ADDED or (action == "own" and grade not in owned.OWN["grades"]):
            raise api.Problem(400, "Choose an action and a valid grade.")
        row, version = cached
        fields = catalogue.spec(row)
        try:
            ref = reference(row)
        except catalogue_quota.Limited:
            raise
        except SOURCE_ERRORS as exc:
            raise api.Problem(
                502, "The artwork could not be saved. Nothing was added. Try again later."
            ) from exc
        if ref:
            fields["refs"] = [ref]
        with db.tx() as c:
            c.execute("BEGIN IMMEDIATE")
            wants, current = collectr.snapshot(c)
            if current != version or catalogue.matching(wants, row) or not valid(c, key):
                raise api.Problem(409, STALE)
            wid = catalogue.insert(c, fields, action == "want")
            dest = f"/wants/{wid}"
            if action == "own":
                DB.own(c, wid, grade)
                dest = f"/owned#own-{wid}"
            elif action == "submit":
                gid = grading.insert_submission_card(c, fields | {"_id": wid})
                dest = f"/grading/cards/{gid}?done=tosubmit"
            c.execute("DELETE FROM catalogue_cache WHERE key=?", (key,))
        return dest

    @app.post("/catalogue/add")
    def add(request: Request, token: str = Form(), action: str = Form(), grade: str = Form("")):
        try:
            dest = store(token, action, grade)
        except catalogue_quota.Limited as exc:
            return exhausted(request, exc, "Nothing was added.")
        except api.Problem as exc:
            return problem(request, exc.error, exc.status)
        return RedirectResponse(dest, status_code=303)

    def waiting(exc: catalogue_quota.Limited, explanation: str = "") -> JSONResponse:
        """A card service's own limit, as the phone reads a refusal."""
        resp = api.problem(429, f"{exc} {explanation}".strip())
        resp.headers.update(exc.headers)
        return resp

    def picture(row: dict, token: str, index: int) -> str:
        return f"/catalogue/art/{token}/{index}" if row.get("image_id") else row["art"]

    @app.get("/api/v1/catalogue")
    def phone_search(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        game: str = "pokemon",
        name: str = "",
        code: str = "",
        no: str = "",
        lang: str = "en",
        start: int = 0,
    ):
        """The Catalogue page's automatic search. Blank terms ask no one: only the choices come."""
        name, code, no = name.strip(), code.strip(), no.strip()
        result: list[dict] = []
        limited = False
        if any((name, code, no)):
            try:
                result, limited = searched(
                    game=game, name=name, code=code, no=no, lang=lang, start=start
                )
            except catalogue_quota.Limited as exc:
                return waiting(exc)
        rows = result[start : start + catalogue.LIMIT]
        token = secrets.token_hex(16) if rows else ""
        if rows:
            catalogue.remember(db, "search:" + token, rows, PREVIEW)
        return {
            "games": [{"value": k, "label": v} for k, v in catalogue.GAMES],
            "langs": [{"value": k, "label": v} for k, v in catalogue.LANGS.items()],
            "token": token,
            "note": LIMITED if limited else None,
            "next": start + len(rows) if len(result) > start + len(rows) else None,
            "rows": [
                {
                    "index": i,
                    "name": row["name"],
                    "detail": " · ".join(
                        filter(
                            None,
                            (row["set_name"], f"{row['code']} #{row['no']}", row.get("finish")),
                        )
                    ),
                    "image": row["art"],
                }
                for i, row in enumerate(rows)
            ],
        }

    @app.get("/api/v1/catalogue/{token}/{index}")
    def phone_print(token: str, index: int) -> dict:
        """One printing: its facts, the wants that already name it, and what adding it needs."""
        row, _, hits, version, art_wait = chosen(token, index)
        art = picture(row, token, index)
        facts = [("Set", row["set_name"]), ("Number", f"{row['code']} #{row['no']}")]
        finish = row.get("finish")
        if row["game"] == "pokemon" and not finish:
            finish = " · ".join(["Unverified", *(row.get("variants") or [])])
        # a Pokémon row keeps its rarity as its treatment
        kind = "Rarity" if row["game"] == "pokemon" else "Treatment"
        facts += [
            ("Finish", finish),
            ("Rarity", row.get("rarity")),
            (kind, row.get("treatments")),
        ]
        facts += [
            (f"TCGplayer raw market, {sold_as}", f"${amount:,.2f}")
            for sold_as, amount in row.get("quotes") or []
        ]
        return {
            "name": row["name"],
            "image": "" if art_wait else art,
            "facts": [{"label": k, "value": v} for k, v in facts if v],
            "note": (
                f"{art_wait} Artwork is required before adding this printing."
                if art_wait
                else None if art else "No official artwork available for this printing."
            ),
            "have": [
                {
                    "id": w["_id"],
                    "name": w["who"],
                    "state": (
                        w["_owned"]["grade"]
                        if w.get("_owned")
                        # the snapshot leaves out whether a want is on
                        else "Watching" if (db.want(w["_id"]) or {}).get("_enabled") else "Paused"
                    ),
                }
                for w in hits
            ],
            # null while there is nothing to add: it is in Sleeper already, or its art must wait
            "token": None if hits or art_wait else offer(row, version),
            "grades": list(owned.OWN["grades"]),
        }

    @app.post("/api/v1/catalogue/add", status_code=201)
    def phone_add(body: dict[str, str]):
        action = body.get("action", "")
        try:
            store(body.get("token", ""), action, body.get("grade", ""))
        except catalogue_quota.Limited as exc:
            return waiting(exc, "Nothing was added.")
        return {"message": ADDED[action]}

    @app.get("/collectr/preview")
    def expired():
        """A search puts itself in the address, so a reload asks for the preview without its file."""
        return RedirectResponse("/collectr", status_code=303)

    @app.get("/collectr")
    def upload(request: Request):
        return page(request, "collectr.html")

    @app.post("/collectr/preview")
    def preview(request: Request, file: UploadFile = File()):
        try:
            rows = collectr.parse(file.file.read(collectr.MAX_BYTES + 1))
        except (csv.Error, UnicodeError):
            return problem(request, "Use an unmodified UTF-8 CSV file.")
        except ValueError as exc:
            return problem(request, str(exc))
        with db.tx() as c:
            c.execute("BEGIN")
            wants, version = collectr.snapshot(c)
        plans = collectr.plan(rows, wants)
        token = secrets.token_hex(16)
        catalogue.remember(db, "import:" + token, [plans, version], PREVIEW)
        return page(
            request,
            "collectr.html",
            plans=plans,
            token=token,
            day=rows[0]["day"],
            counts=Counter(p["status"] for p in plans),
            changes=sum(bool(p["action"]) for p in plans),
        )

    @app.post("/collectr/apply")
    def confirm(request: Request, token: str = Form(), selected: list[int] = Form(default=[])):
        key = "import:" + token
        saved = catalogue.recall(db, key)
        if not saved:
            return problem(request, STALE, 409)
        plans, version = saved
        if (
            not selected
            or len(set(selected)) != len(selected)
            or any(not 0 <= i < len(plans) or not plans[i]["action"] for i in selected)
        ):
            return problem(request, "Select one or more available changes from the preview.")
        chosen = [plans[i] for i in selected]
        for item in chosen:
            if item["action"] != "new":
                continue
            try:
                row = collectr.resolve(db, item, wallet_key)
                if not row:
                    raise ValueError("Ambiguous printing")
                fields = catalogue.spec(row)
                if row["game"] == "pokemon":
                    fields["who"] = item["card"]["who"]
                art = reference(row)
                if art:
                    fields["refs"] = [art]
                item["spec"] = fields
                item["printing"] = row
            except catalogue_quota.Limited as exc:
                return exhausted(
                    request,
                    exc,
                    "Nothing was applied. Retry with fewer new cards or preview the CSV again later.",
                )
            except SOURCE_ERRORS:
                return problem(
                    request,
                    f"Could not verify {item['name']}. Nothing was applied. Deselect this row and find it in the catalogue.",
                )
        with db.tx() as c:
            c.execute("BEGIN IMMEDIATE")
            wants, current = collectr.snapshot(c)
            if current != version or not valid(c, key):
                return problem(request, STALE, 409)
            seen: list[dict] = []
            for item in chosen:
                if item["action"] == "new":
                    if catalogue.matching(wants + seen, item["printing"]):
                        return problem(
                            request,
                            "A printing is already in Sleeper or selected twice. Nothing was applied.",
                            409,
                        )
                    seen.append(item["spec"])
            collectr.apply(c, chosen)
            c.execute("DELETE FROM catalogue_cache WHERE key=?", (key,))
        return page(request, "collectr.html", done=Counter(p["action"] for p in chosen))
