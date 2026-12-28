"""How each page opens, as a table or as cards: Luke's choice, made on the Settings page. The switch
on a page (its ``view`` parameter) changes that visit only. Also which sub-sets on Wanted hide their
greyed-out cards. The phone keeps its own choices."""

from __future__ import annotations

import urllib.parse
from typing import Any, Callable, Mapping

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fieldkit import people
from fieldkit.config import Common

from .cards import VIEW_LABELS
from .db import DB

KEY = "views"  # kv: {page: "table" or "cards"}, the pages Luke has chosen for
GREYED = "greyed_hidden"  # kv: "franchise/sub-set" of each that hides its greyed-out cards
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


def add_routes(
    app: FastAPI, env: Any, db: DB, page: Callable[..., HTMLResponse], common: Common
) -> None:
    """The Settings page, and what ``_views.html`` asks; ``env`` is the templates' own."""
    env.globals.update(
        view_choices=CHOICES,
        view_opens=lambda name: opens(db)[name],
        view_now=lambda query, name: now(db, query, name),
        greyed_hidden=lambda: db.get(GREYED, []),
    )

    @app.post("/wants/sets/greyed")
    def greyed(request: Request, name: str = Form(), hide: bool = Form()) -> RedirectResponse:
        kept = [x for x in db.get(GREYED, []) if x != name]
        db.put(GREYED, kept + [name] if hide else kept)
        anchor = urllib.parse.quote(name.replace(" ", "-"))
        return RedirectResponse(f"/wants?{request.query_params}#{anchor}", status_code=303)

    # The newsletter toggle on that page. The owner of SLEEPER_SUMMARY_TO starts opted in to the
    # email, anybody else opted out.
    people.mount(app, db=db, common=common)

    @app.get("/settings", response_class=HTMLResponse)
    def settings(request: Request, saved: int = 0) -> HTMLResponse:
        return page(
            request,
            "settings.html",
            pages=PAGES,
            now=opens(db),
            saved=saved,
            newsletter=people.state(request),
        )

    @app.post("/settings")
    async def save(request: Request) -> RedirectResponse:
        form = await request.form()
        sent = {k: form[k] for k, _, _ in PAGES if form.get(k) in dict(CHOICES)}
        db.put(KEY, opens(db) | sent)
        return RedirectResponse("/settings?saved=1", status_code=303)


def listing_filters(request: Request) -> str:
    """Keep the list selection on a visit from the same site's Deals page."""
    try:
        previous = urllib.parse.urlsplit(request.headers.get("referer", ""))
    except ValueError:
        return ""
    if (
        previous.netloc == request.url.netloc
        and previous.scheme in ("http", "https")
        and previous.path == "/"
    ):
        return previous.query
    return ""


def listing_return(filters: str) -> str:
    """A submitted filter is never a destination. Rebuild a local list URL from its fields."""
    allowed = {
        "show",
        "want",
        "set",
        "held",
        "kind",
        "buy",
        "max",
        "sort",
        "group",
        "view",
        "from",
        "q",
        "page",
    }
    pairs = [(key, value) for key, value in urllib.parse.parse_qsl(filters) if key in allowed]
    return "/?" + urllib.parse.urlencode(pairs) if pairs else "/"
