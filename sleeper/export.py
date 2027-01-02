"""A wants checklist to share: a self-contained HTML file per set, with the card pictures inlined.

It answers "which cards am I looking for?" for someone sorting bulk: picture, name and print code
of every want that is switched on, or of every card of one set I have no copy of. Prices and
ceilings stay out of it.
"""

from __future__ import annotations

import base64
import datetime as dt
import re
from collections import Counter
from pathlib import Path
from typing import Callable

import cv2
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.templating import Jinja2Templates
from fieldkit import guard, pages

from . import photos
from .db import DB
from .groups import ordered_sets, rarity
from .match import card_numbers

EXPORT_LAST = "export_last"  # kv: the print sets, treatments and format last exported
# A Magic want names its print in its title, e.g. "Summon: Anima FIN #364" or "Yojimbo SLD #7004".
MTG_CODE = re.compile(r"(?<![\w'])([A-Za-z]{3})\s*#\s*\w+")
UA_CODE = re.compile(r"^\s*([A-Z0-9]+)/")
# What a print code means to someone holding the card: the set, and where its cards come from.
SET_NAMES = {
    "FIN": "Final Fantasy, main set (play and collector boosters)",
    "FIC": "Final Fantasy Commander (Commander decks, collector boosters, bundles; not play boosters)",
    "FCA": "Final Fantasy Through the Ages (one in some play boosters)",
    "SLD": "Secret Lair (sold direct, never in boosters)",
    "TLA": "Avatar: The Last Airbender, main set",
    "TLE": "Avatar: The Last Airbender Eternal",
    "SPM": "Marvel's Spider-Man, main set",
    "LTR": "The Lord of the Rings, main set",
    "LTC": "The Lord of the Rings Commander",
}
UA_SET = re.compile(r"^U([AE])(\d+)(BT|ST)$")  # Union Arena: Japanese (A) or English (E) prints
MTG_NUMBER = re.compile(r"#\s*0*(\d+)")  # "Summon: Anima FIN #0364"
THUMB_W = 240  # px: sharp enough to recognise the art, small enough for a few hundred cards


def thumb(path: Path) -> str:
    """The picture as a small JPEG data URI, or "" when it can't be read."""
    img = cv2.imread(str(path))
    if img is None:
        return ""
    h, w = img.shape[:2]
    if w > THUMB_W:
        img = cv2.resize(img, (THUMB_W, round(h * THUMB_W / w)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 72])
    return "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode() if ok else ""


def print_set(w: dict) -> str:
    """The print set the card of a want comes from: FIN, FIC, SLD, UE15BT, UEPR... else its series."""
    if w.get("_print_set"):
        return str(w["_print_set"])
    m = UA_CODE.match(str(w.get("cards") or ""))
    if m:
        return m.group(1).upper()
    series = w.get("set") or ""
    for m in MTG_CODE.finditer(str(w.get("who") or "")):
        code = m.group(1)  # a set code is written in capitals, or is the series itself ("fin #526")
        if code.isupper() or code.upper() == series.upper():
            return code.upper()
    return series


def set_name(code: str) -> str:
    """A plain description of a print code, or "" when it is not one we know."""
    if code in SET_NAMES:
        return SET_NAMES[code]
    m = UA_SET.match(code)
    if m:
        lang = "Japanese" if m.group(1) == "A" else "English"
        kind = "booster" if m.group(3) == "BT" else "starter deck"
        return f"Union Arena {lang} {kind} {int(m.group(2))}"
    if code in ("UEPR", "UAPR"):
        return f"Union Arena {'English' if code == 'UEPR' else 'Japanese'} promo"
    return ""


def number(w: dict) -> int:
    """The collector number of the card a want is after, for sorting; very large when it has none."""
    listed = sorted(int(n) for n in card_numbers(str(w.get("cards") or "")) if n.isdigit())
    if listed:  # the print code: "UE15BT/EVA-1-005_p1", "EVA-1-005", "011"
        return listed[0]
    m = MTG_NUMBER.search(str(w.get("who") or ""))
    if m:
        return int(m.group(1))
    return 10**9


def pick_id(w: dict) -> str:
    """The checkbox value for the print set of a want: series and code, as promos share UEPR."""
    return f"{w.get('set') or ''}:{print_set(w)}"


def chosen(w: dict, codes: set[str], kinds: set[str]) -> bool:
    """Is a want on and inside the picked print sets and treatments (an empty pick takes all)?"""
    return bool(w.get("_enabled")) and (
        (not codes or pick_id(w) in codes) and (not kinds or rarity(w) in kinds)
    )


def checklist(
    wants: list[dict], order: list[str], refs_dir: Path, skipped: Callable[[dict], set[str]]
) -> list[dict]:
    """The wants given, one group per print set (series in the saved order, then code), each
    card with the file of its first kept picture, or None, sorted by collector number."""
    by_code: dict[tuple[str, str], list[dict]] = {}
    for w in wants:
        by_code.setdefault((w.get("set") or "", print_set(w)), []).append(w)
    home = refs_dir.resolve()  # a ref naming a path outside the refs folder is never read
    groups = []
    for series in ordered_sets({x for x, _ in by_code}, order):
        # the series' own main set first, then the rest by code
        codes = sorted((c != series, c) for x, c in by_code if x == series)
        for _, code in codes:
            cards = []
            for w in sorted(by_code[(series, code)], key=lambda w: (number(w), w.get("who", ""))):
                refs = [r for r in photos.refs_for(w, refs_dir) if r.resolve().is_relative_to(home)]
                kept = [r for r in refs if r.name not in skipped(w)]  # all unticked: no picture
                cards.append(
                    {
                        "id": str(w.get("_id") or w.get("who", "")),
                        "who": w.get("who", ""),
                        "cards": w.get("cards") or w.get("sub", ""),
                        "art": kept[0] if kept else None,
                    }
                )
            title = code if code == series or not series else f"{series}: {code}"
            groups.append(
                {
                    "id": f"{series}:{code}",
                    "title": title or "No set",
                    "about": set_name(code),
                    "cards": cards,
                }
            )
    return groups


def pdf(html: str) -> bytes:
    """The checklist printed to A4 by the headless browser the sweeps already use."""
    from playwright.sync_api import (  # pylint: disable=import-outside-toplevel
        sync_playwright,
    )

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chromium", args=["--disable-dev-shm-usage"])
        try:
            page = browser.new_page()
            page.set_content(html, wait_until="load")
            margin = {"top": "12mm", "bottom": "12mm", "left": "10mm", "right": "10mm"}
            return page.pdf(format="A4", print_background=True, margin=margin)
        finally:
            browser.close()


def add_routes(
    app: FastAPI,
    db: DB,
    refs_dir: Path,
    tpl: Jinja2Templates,
    set_order: str,
    skipped: Callable[[dict], set[str]],
    lacking: Callable[[DB], list[dict]],
) -> None:
    """/export (pick print sets, treatments and format), /export/download (the file) and
    /export/missing (the cards of one set I have no copy of, ``lacking``), which the phone reads
    for every set from /api/v1/missing."""

    def checklist_html(wants: list[dict], only: str) -> str:
        groups = checklist(wants, db.get(set_order, []), refs_dir, skipped)
        for c in (c for g in groups for c in g["cards"]):
            c["img"] = thumb(c["art"]) if c["art"] else ""
        today = dt.date.today().isoformat()
        return tpl.get_template("export_file.html").render(groups=groups, today=today, only=only)

    def attached(html: str, label: str, fmt: str) -> Response:
        name = re.sub(r"[^A-Za-z0-9-]+", "-", label).strip("-") or "cards"
        filename = f"card-wants-{name}-{dt.date.today().isoformat()}.{fmt}"
        disposition = {"content-disposition": f'attachment; filename="{filename}"'}
        if fmt == "pdf":
            return Response(pdf(html), media_type="application/pdf", headers=disposition)
        return HTMLResponse(html, headers=disposition)

    @app.get("/export", response_class=HTMLResponse)
    def export_page(request: Request):
        wants = [w for w in db.wants() if w.get("_enabled")]
        codes: dict[str, dict[str, int]] = {}  # series -> print set -> cards
        kinds: dict[str, int] = {}
        for w in wants:
            series = codes.setdefault(w.get("set") or "", {})
            series[pick_id(w)] = series.get(pick_id(w), 0) + 1
            kinds[rarity(w)] = kinds.get(rarity(w), 0) + 1
        gaps: dict[str, Counter[str]] = {}  # series -> print set -> cards with no copy
        for w in lacking(db):
            gaps.setdefault(w.get("set") or "", Counter())[pick_id(w)] += 1
        order = db.get(set_order, [])
        last = db.get(EXPORT_LAST, {})
        return tpl.TemplateResponse(
            request,
            "export.html",
            {
                "nav": "export",
                "gaps": [
                    (
                        x or "No set",
                        [
                            (pick, f"{pick.split(':', 1)[1] or 'No code'} ({n})")
                            for pick, n in sorted(gaps[x].items())
                        ],
                    )
                    for x in ordered_sets(gaps, order)
                ],
                "series": [(x, sorted(codes[x].items())) for x in ordered_sets(codes, order)],
                "kinds": sorted(kinds.items()),
                "set_name": set_name,
                "total": len(wants),
                "codes_on": set(last.get("codes") or []),
                "kinds_on": set(last.get("kinds") or []),
                "fmt": last.get("format", "html"),
            },
        )

    @app.get("/export/download")
    def export_download(request: Request):
        q = request.query_params
        codes, kinds = set(q.getlist("code")), set(q.getlist("kind"))
        fmt = "pdf" if q.get("format") == "pdf" else "html"
        wants = [w for w in db.wants() if chosen(w, codes, kinds)]
        if not wants:
            raise pages.not_found(
                "No cards match those print sets and treatments", "Open Export", "/export"
            )
        if guard.opened_by_person(request):  # not when another site sent the browser here
            db.put(EXPORT_LAST, {"codes": sorted(codes), "kinds": sorted(kinds), "format": fmt})
        picked = sorted({c.split(":", 1)[-1] or "no-code" for c in codes})
        label = "-".join(picked) if 0 < len(picked) <= 3 else "cards"
        only = ", ".join(picked) if 0 < len(picked) <= 3 else ""
        return attached(checklist_html(wants, only), label, fmt)

    @app.get("/export/missing", response_class=HTMLResponse)
    def export_missing(code: str = "", format: str = ""):
        wants = [w for w in lacking(db) if pick_id(w) == code]
        if not wants:
            raise pages.not_found("No cards are missing from that set", "Open Export", "/export")
        only = code.split(":", 1)[-1] or "no-code"
        html = checklist_html(wants, only)
        return attached(html, f"missing-{only}", "pdf") if format == "pdf" else HTMLResponse(html)

    @app.get("/api/v1/missing")
    def missing_cards() -> dict:
        """The cards I have neither raw nor graded, by print set, as Export lists them. One on
        Wanted has the number of its want as ``id``, its Owned button and whether raw copies are
        watched, so the phone opens the same page as from Wanted; the rest have null for both.
        """
        from .owned import OWN  # pylint: disable=import-outside-toplevel  # a cycle

        wants = lacking(db)
        wanted = {str(w["_id"]): w for w in wants if "_id" in w}
        groups = checklist(wants, db.get(set_order, []), refs_dir, skipped)
        for c in (c for g in groups for c in g["cards"]):
            art = c.pop("art")
            c["name"], c["detail"] = c.pop("who"), c.pop("cards")
            c["image"] = f"/small/{art.name}" if art else ""
            c["image_full"] = f"/refs/{art.name}" if art else ""
            w = wanted.get(c["id"])
            c["own"] = OWN if w else None
            c["raw"] = w.get("raw") is not False if w else None
        return {"total": sum(len(g["cards"]) for g in groups), "sets": groups}
