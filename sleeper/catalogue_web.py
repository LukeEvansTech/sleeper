"""Catalogue and Collectr pages. Confirmation posts only identify a server-side choice."""

from __future__ import annotations

import csv
import secrets
import sqlite3
from collections import Counter
from collections.abc import Callable
from urllib.parse import urlencode

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import RedirectResponse, Response

from . import catalogue, catalogue_quota, collectr, grading, owned, pokemon_sources
from .config import Settings
from .db import DB

SOURCE_ERRORS = pokemon_sources.ERRORS
STALE = "The collection changed or this preview expired. Start again to see the current records."
PREVIEW = 1800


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
        if start < 0 or start > 10000:
            return problem(request, "Check the page number.")
        if source not in dict(sources):
            return problem(request, "This source is unavailable. Choose another catalogue.")
        if game == "pokemon" and any((name, code, no)):
            if source == "data" and (lang != "en" or not code):
                return problem(request, "Pokémon TCG Data needs an exact English set name or code.")
            if source == "wallet" and (
                lang not in pokemon_sources.WALLET_LANGS or not (name or no)
            ):
                return problem(
                    request, "PokeWallet needs a name or number and English or Japanese."
                )
        try:
            result, limited = pokemon_sources.search(
                db, wallet_key, source, game, name, code, no, lang, start
            )
        except catalogue_quota.Limited as exc:
            return exhausted(request, exc, "You can still search TCGdex or use cached results.")
        except SOURCE_ERRORS:
            return problem(
                request,
                "The catalogue could not complete this search. Check the terms or try again later.",
                502,
            )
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
        rows = catalogue.recall(db, "search:" + token)
        if not rows or not 0 <= index < len(rows):
            return problem(request, STALE, 409)
        try:
            row = catalogue.details(db, rows[index])
            fields = catalogue.spec(row)
        except SOURCE_ERRORS:
            return problem(request, "Could not verify this printing. Try again later.", 502)
        with db.tx() as c:
            c.execute("BEGIN")
            wants, version = collectr.snapshot(c)
        hits = catalogue.matching(wants, row)
        can_compare = bool(settings.justtcg_key and fields.get("tcgplayer"))
        quotes = None
        comparison_wait = ""
        art_wait = ""
        if row.get("image_id"):
            pause = catalogue_quota.status(db, "pokewallet").message
            if pause and not catalogue.recall(db, "wallet:art:" + row["image_id"]):
                art_wait = pause
        if can_compare and compare:
            try:
                quotes = catalogue.just_quotes(db, settings.justtcg_key, fields["tcgplayer"])
            except catalogue_quota.Limited as exc:
                comparison_wait = str(exc)
            except SOURCE_ERRORS:
                pass
        key = secrets.token_hex(16)
        if not hits and not art_wait:
            catalogue.remember(db, "print:" + key, [row, version], PREVIEW)
        return page(
            request,
            "catalogue_print.html",
            row=row,
            fields=fields,
            art=f"/catalogue/art/{token}/{index}" if row.get("image_id") else row["art"],
            hits=hits,
            can_compare=can_compare,
            compare=compare,
            just_quotes=quotes,
            comparison_wait=comparison_wait,
            art_wait=art_wait,
            token=key,
            grades=owned.OWN["grades"],
        )

    @app.post("/catalogue/add")
    def add(request: Request, token: str = Form(), action: str = Form(), grade: str = Form("")):
        key = "print:" + token
        cached = catalogue.recall(db, key)
        if not cached:
            return problem(request, STALE, 409)
        if action not in ("want", "own", "submit") or (
            action == "own" and grade not in owned.OWN["grades"]
        ):
            return problem(request, "Choose an action and a valid grade.")
        row, version = cached
        fields = catalogue.spec(row)
        try:
            ref = reference(row)
        except catalogue_quota.Limited as exc:
            return exhausted(request, exc, "Nothing was added.")
        except SOURCE_ERRORS:
            return problem(
                request, "The artwork could not be saved. Nothing was added. Try again later.", 502
            )
        if ref:
            fields["refs"] = [ref]
        with db.tx() as c:
            c.execute("BEGIN IMMEDIATE")
            wants, current = collectr.snapshot(c)
            if current != version or catalogue.matching(wants, row) or not valid(c, key):
                return problem(request, STALE, 409)
            wid = catalogue.insert(c, fields, action == "want")
            dest = f"/wants/{wid}"
            if action == "own":
                DB.own(c, wid, grade)
                dest = f"/owned#own-{wid}"
            elif action == "submit":
                gid = grading.insert_submission_card(c, fields | {"_id": wid})
                dest = f"/grading/cards/{gid}?done=tosubmit"
            c.execute("DELETE FROM catalogue_cache WHERE key=?", (key,))
        return RedirectResponse(dest, status_code=303)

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
