"""A Magic listing of another printing of the wanted card, found by the number in its title or by
the drawing in its photo: it goes to the want for that printing, or is blocked.

The words of a want often fit every printing of its card: "Surge Foil" sells the $4 Terra #223 beside
the $400 borderless #212. Scryfall says which numbers a card has in the set and which drawing each
printing carries. Printings that share a drawing cannot be told apart in a photo, so only the title's
number parts those."""

# pylint: disable=protected-access  # it fetches and saves art the way photos does

from __future__ import annotations

import json
import logging
import re
import tempfile
import time
import urllib.error
from pathlib import Path

from . import match, photos, value
from .config import Settings
from .db import DB

log = logging.getLogger(__name__)

DAYS = 30  # a set gains printings for a while after its release
MOST_ART = 12  # drawings compared; a card reprinted for decades has more
BEFORE = 60.0  # seconds for the photos of deals and slabs, which hold the alerts
AFTER = 180.0  # for every other listing's, after the alerts; what is left waits for a sweep
PAUSE = 1.0  # after each Scryfall call: it refuses after some 50 at three a second, then bans
REFUSED = "printings_refused"  # kv: when Scryfall last refused; nothing is asked for an hour
NONE: dict = {"names": [], "numbers": [], "art": []}
PRINT = re.compile(r"\b([A-Z][A-Z0-9]{2,3}) #([\w-]+)")  # "FIC #212", "PPRO #2025-3"
# a collector number as a title writes it; not a price, a part of a word, a ratio or a quantity
TITLE_NO = re.compile(r"(?<![\w$.,/])(#?)(\d{1,4}[a-z]?)(?![\w%]|[.,/]\d)", re.I)


def own(w: dict) -> tuple[str, str] | None:
    """(set code, collector number) of a Magic want named "Terra FIC #212", else None."""
    if w.get("set") in ("PKM", "DBS", *photos.UA_TAGS):
        return None
    m = PRINT.search(w.get("who") or "")
    return (m[1].lower(), m[2].lstrip("0").lower()) if m else None


def _name(w: dict) -> str:
    return photos._face(PRINT.split(w["who"], maxsplit=1)[0])


def _drawing(card: dict) -> tuple[str, str]:
    face = (card.get("card_faces") or [card])[0]
    uris = card.get("image_uris") or face.get("image_uris") or {}
    return card.get("illustration_id") or face.get("illustration_id") or "", uris.get("large", "")


def _ask(url: str) -> dict:
    try:
        return json.loads(photos._get(url))
    finally:
        time.sleep(PAUSE)


def fetch(code: str, number: str) -> dict:
    """{"names": the card's, "numbers": its other numbers in the set, "art": [[file name, address]],
    one for each drawing this printing does not carry}; all empty when Scryfall has no such card."""
    try:
        card = _ask(f"{photos.MTG_API}/{code}/{number}")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return NONE
        raise
    every = _ask(card["prints_search_uri"])["data"]
    mine = _drawing(card)[0]
    numbers: set[str] = set()
    art: dict[str, list[str]] = {}
    for c in sorted(every, key=lambda c: c["set"] != code):  # the wanted set's own first
        if c["set"] == code and c["collector_number"].lower() != number:
            numbers.add(c["collector_number"].lower())
        drawing, url = _drawing(c)
        if mine and drawing not in ("", mine) and url.startswith("https://"):
            name = photos.printing_file(c["set"], re.sub(r"\W", "_", c["collector_number"]))
            art.setdefault(drawing, [name, url])
    face = (card.get("card_faces") or [card])[0]
    names = {
        photos._face(str(x.get(k) or "")) for x in (card, face) for k in ("name", "flavor_name")
    }
    return {
        "names": sorted(names - {""}),
        "numbers": sorted(numbers),
        "art": list(art.values())[:MOST_ART],
    }


def others(db: DB, w: dict, ask: bool = True) -> dict:
    """``fetch`` for a want, kept for ``DAYS``; ``NONE`` for a want that is not a Magic printing or
    whose number is another card's, and when it is not kept yet and cannot be asked now."""
    key = own(w)
    if not key:
        return NONE
    name = f"printings:{key[0]}:{key[1]}"
    got = db.get(name, None)
    old = not got or got["at"] < time.time() - DAYS * 86400
    if old and ask and db.get(REFUSED, 0) < time.time() - 3600:
        try:
            got = fetch(*key) | {"at": time.time()}
            db.put(name, got)
        except Exception as e:  # pylint: disable=broad-exception-caught
            log.warning("printings of %s %s not read: %s", *key, type(e).__name__)
            if getattr(e, "code", 0) in (403, 429):
                db.put(REFUSED, time.time())
            else:  # this card alone: asked again tomorrow, not for each of its listings
                got = (got or NONE) | {"at": time.time() - (DAYS - 1) * 86400}
                db.put(name, got)
    return got if got and any(n in _name(w) for n in got["names"]) else NONE


def named(w: dict, title: str, numbers: list[str]) -> str:
    """The other printing's number a title names, "" when it names the wanted one or none. A number
    the want itself mentions (its patterns, its card list) is wanted too."""
    key = own(w)
    if not key:
        return ""
    said = " ".join(str(w.get(k) or "") for k in ("id", "need", "cards")).lower()
    wanted = {n.lstrip("0") for n in re.findall(r"\d+[a-z]?", said)} | {key[1]}
    found = []
    for mark, text in TITLE_NO.findall(title):
        year = not mark and len(text) == 4 and text[:2] in ("19", "20")
        if (mark or len(text) > 2) and not year:  # "4 cards" and "PSA 10" are no number
            found.append(text.lstrip("0").lower())
    if any(n in wanted for n in found):
        return ""
    return next((n for n in found if n in numbers), "")


def drawn(w: dict, photo: Path, art: list[list[str]], refs_dir: Path) -> str | None:
    """The file name of the other drawing a photo shows, or "". It must beat the wanted art
    clearly, so a photo that shows neither well is left alone. None when not all could be compared.
    """
    skip = set(w.get("skip") or [])
    mine = [r for r in photos.refs_for(w, refs_dir) if r.name not in skip]
    folder = refs_dir / photos.PRINTS
    folder.mkdir(parents=True, exist_ok=True)
    try:
        if not mine or not all([photos._save(url, folder / name) for name, url in art]):
            return None
    except Exception as e:  # pylint: disable=broad-exception-caught
        log.warning("art of other printings not read: %s", type(e).__name__)
        return None
    best = [photos.score(photo, r, photos.SIDE) for r in mine]
    top, near = max((photos.score(photo, folder / n, photos.SIDE), n) for n, _ in art)
    if min(best) < 0 or top < 0:  # an image that would not decode is no evidence
        return None
    return near if top >= photos.MATCH and top > photos.WRONG_PRINT * max(best) else ""


def _seen(db: DB, s: Settings, w: dict, r: dict, art: list[list[str]], look: bool) -> str:
    """``drawn`` for a listing, compared once for each photo and set of art."""
    refs = [p.name for p in photos.refs_for(w, s.refs_dir)]
    key = json.dumps([r["img"], refs, w.get("skip") or [], [name for name, _ in art]])
    had = db.one(
        "SELECT other FROM printing_checks WHERE item_id = ? AND want_id = ? AND key = ?",
        *(r["item_id"], w["_id"], key),
    )
    if had or not look or not art:
        return had["other"] if had else ""
    with tempfile.TemporaryDirectory() as tmp:
        photo = photos.download(photos.upgrade(r["img"] or ""), Path(tmp) / "photo.jpg")
        other = drawn(w, photo, art, s.refs_dir) if photo else None
    if other is not None:
        db.run(
            "INSERT OR REPLACE INTO printing_checks (item_id, want_id, key, other) "
            "VALUES (?, ?, ?, ?)",
            *(r["item_id"], w["_id"], key, other),
        )
    return other or ""


def _takes(db: DB, x: dict, r: dict, other: str) -> bool:
    """Would this want for another printing of the card take the listing?"""
    about = others(db, x, ask=False)
    return (
        r["kind"] in {k for k, _ in match.searches(x)}
        and match.keep(x, r["kind"], r["title"], r["title"])
        and not named(x, r["title"], about["numbers"])
        and other not in [name for name, _ in about["art"]]
    )


def _place(db: DB, r: dict, to: dict | None, why: str) -> None:
    """Give the listing to the want for its printing, else block it."""
    with db.tx() as c:
        if to:
            cap = match.ceiling(to, r["kind"], r["star"], db.defaults())
            c.execute(
                "UPDATE listings SET want_id = ?, cap = ?, deal = ?, art = NULL "
                "WHERE item_id = ? AND kind = ?",
                (to["_id"], cap, value.wanted(r | {"cap": cap}), r["item_id"], r["kind"]),
            )
            return
        c.execute(
            "INSERT OR REPLACE INTO blocked (item_id, reason) VALUES (?, ?)",
            (r["item_id"], f"another printing: {why}"),
        )
        c.execute("UPDATE listings SET active = 0, deal = 0 WHERE item_id = ?", (r["item_id"],))


def check(db: DB, s: Settings, deals: bool) -> int:
    """Place the live listings that are another printing; returns how many. With ``deals``, only
    deals and slabs, which can send an alert. Every title is read each time, a photo once. One not
    read in time does not hold its alert: a slow Scryfall must not stop them."""
    wants = {w["_id"]: w for w in db.wants(enabled_only=True) if own(w)}
    rows = db.all(
        "SELECT * FROM listings WHERE active = 1 "
        "AND item_id NOT LIKE 'tcg%' AND (? = 0 OR deal = 1 OR kind = 'psa') "
        "ORDER BY deal DESC, first_seen DESC",
        int(deals),
    )
    until, gone = time.monotonic() + (BEFORE if deals else AFTER), 0
    for r in map(dict, rows):
        w = wants.get(r["want_id"])
        if not w:
            continue
        look = time.monotonic() < until
        about = others(db, w, ask=look)
        number = named(w, r["title"], about["numbers"])
        other = "" if number else _seen(db, s, w, r, about["art"], look)
        if number or other:
            same = [x for x in wants.values() if x["_id"] != w["_id"] and _name(x) == _name(w)]
            to = next((x for x in same if _takes(db, x, r, other)), None)
            _place(db, r, to, f"#{number}" if number else Path(other).stem[6:])
            gone += 1
    return gone
