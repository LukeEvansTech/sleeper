"""How each page opens, as a table or as cards: Luke's choice, made on the Settings page. The switch
on a page (its ``view`` parameter) changes that visit only. The phone keeps its own choices."""

from __future__ import annotations

from typing import Any, Callable, Mapping

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from .cards import VIEW_LABELS
from .db import DB

KEY = "views"  # kv: {page: "table" or "cards"}, the pages Luke has chosen for
CHOICES = (("table", VIEW_LABELS["list"]), ("cards", VIEW_LABELS["cards"]))
PAGES = (  # its key, its name on the Settings page, and how it opens until Luke chooses
    ("wants", "Wanted", "cards"),
    ("deals", "Deals", "table"),
    ("card", "A card's page", "table"),
    ("ended", "Ended", "table"),
    ("owned", "Owned", "table"),
    ("grading", "Grading", "table"),
)


def opens(db: DB) -> dict[str, str]:
    """{page: the view it opens in}."""
    kept = db.get(KEY, {})
    return {k: kept[k] if kept.get(k) in dict(CHOICES) else first for k, _, first in PAGES}


def now(db: DB, query: Mapping[str, str], name: str) -> str:
    """ "table" or "cards": how a page is drawn this time."""
    asked = query.get("view", "")
    return asked if asked in dict(CHOICES) else opens(db)[name]


def add_routes(app: FastAPI, env: Any, db: DB, page: Callable[..., HTMLResponse]) -> None:
    """The Settings page, and what ``_views.html`` asks; ``env`` is the templates' own."""
    env.globals.update(
        view_choices=CHOICES,
        view_opens=lambda name: opens(db)[name],
        view_now=lambda query, name: now(db, query, name),
    )

    @app.get("/settings", response_class=HTMLResponse)
    def settings(request: Request, saved: int = 0) -> HTMLResponse:
        return page(request, "settings.html", pages=PAGES, now=opens(db), saved=saved)

    @app.post("/settings")
    async def save(request: Request) -> RedirectResponse:
        form = await request.form()
        sent = {k: form[k] for k, _, _ in PAGES if form.get(k) in dict(CHOICES)}
        db.put(KEY, opens(db) | sent)
        return RedirectResponse("/settings?saved=1", status_code=303)
