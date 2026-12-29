"""A Magic listing of another printing of the wanted card, found by the number in its title or by
the drawing in its photo. It is taken off that want only: the want for the other printing, if there
is one, finds it by itself at the next search.

The words of a want often fit every printing of its card: "Surge Foil" sells the $4 Terra #223 beside
the $400 borderless #212. Scryfall says which numbers a card has in the set and which drawing each
printing carries. Printings that share a drawing cannot be told apart in a photo, so only the title's
number parts those."""

# pylint: disable=protected-access  # it fetches and saves art the way photos does

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import sqlite3
import tempfile
import time
import urllib.error
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from fieldkit import pages

from . import match, photos, slab
from .config import Settings
from .db import DB

log = logging.getLogger(__name__)

DAYS = 30  # a set gains printings for a while after its release
MOST_ART = 12  # drawings compared; a card reprinted for decades has more
BEFORE = 60.0  # seconds for the photos of deals and slabs, which hold the alerts
STANDS = 7  # days a listing stays off the want: a seller may correct the title or the photo
AFTER = 180.0  # for every other listing's, after the alerts; what is left waits for a sweep
PAUSE = 1.0  # after each Scryfall call: it refuses after some 50 at three a second, then bans
REFUSED = "printings_refused"  # kv: when Scryfall last refused; nothing is asked for an hour
KEPT = "kept"  # the basis of a verdict Luke overruled: it stands for good
FOILS = {
    "surgefoil": "Surge foil",
    "chocobotrackfoil": "Chocobo Track foil",
    "galaxyfoil": "Galaxy foil",
    "raisedfoil": "Raised foil",
    "neonink": "Neon ink",
    "halofoil": "Halo foil",
    "textured": "Textured foil",
}
NONE: dict = {"names": [], "numbers": [], "same_number": [], "art": []}
PRINT = re.compile(r"\b([A-Z][A-Z0-9]{2,3}) #([\w-]+)")  # "FIC #212", "PPRO #2025-3"
# a collector number as a title writes it; not a price, a part of a word or a quantity
TITLE_NO = re.compile(r"(?:(#)\s*|(?<![\w$.,/]))(\d{1,4}[a-z]?)(?![\w%]|[.,]\d)", re.I)
NOISE = re.compile(r"\bpop\W*\d+|\d+\s*/\s*\d+", re.I)  # how many PSA graded, a serial number


def own(w: dict) -> tuple[str, str] | None:
    """(set code, collector number) of a Magic want named "Terra FIC #212", or "Cloud #0564" with
    its set kept apart, else None."""
    if w.get("set") in ("PKM", "DBS", *photos.UA_TAGS):
        return None
    who = w.get("who") or ""
    m = PRINT.search(who) or re.search(r"()#([\w-]+)", who)
    code = m[1] or w.get("set") or "" if m else ""
    return (code.lower(), m[2].lstrip("0").lower()) if m and code else None


def special_foil(card: dict) -> str:
    return next((v for k, v in FOILS.items() if k in card.get("promo_types", [])), "")


def details(card: dict) -> dict:
    """Printing facts shared by the bundled checklists and the monthly Scryfall read."""
    effects = card.get("frame_effects", [])
    frame = ""
    if card.get("border_color") == "borderless":
        frame = "Borderless"
    elif "extendedart" in effects:
        frame = "Extended art"
    elif "showcase" in effects:
        frame = "Showcase"
    rarity = card.get("rarity", "")
    finish = special_foil(card)
    if not finish and card.get("finishes") == ["foil"]:
        finish = "Foil"
    return {
        "finish": "Neon Ink foil" if finish == "Neon ink" else finish,
        "frame": frame,
        "rarity": "Mythic rare" if rarity == "mythic" else rarity.capitalize(),
        "language": {"en": "English", "ja": "Japanese"}.get(card.get("lang", ""), ""),
    }


def _is(w: dict, names: list[str]) -> bool:
    """Is the want for a card of one of these names? "Kefka FIN #543" is Kefka, Court Mage."""
    name = photos._face(re.split(r"\s(?:\w{3,4}\s+)?#", w["who"], maxsplit=1)[0])
    return bool(name) and any(n in name or name in n for n in names)


def matches_card(w: dict, name: str) -> bool:
    face = photos._face(name)
    return bool(face) and _is(w, [face])


def _wanted(w: dict) -> set[str]:
    """Its own number and any the want itself mentions, in its patterns or its card list."""
    said = " ".join(str(w.get(k) or "") for k in ("id", "need", "cards")).lower()
    key = own(w)
    return {n.lstrip("0") for n in re.findall(r"\d+[a-z]?", said)} | ({key[1]} if key else set())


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
    """{"names": the card's, "numbers": its other numbers in the set,
    "same_number": other sets with that number, "art": [[file name,
    address, every printing with that drawing]], one for each drawing this printing lacks}; all empty when Scryfall has no such card.
    """
    try:
        card = _ask(f"{photos.MTG_API}/{code}/{number}")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return NONE
        raise
    every = _ask(card["prints_search_uri"])["data"]
    mine = _drawing(card)[0]
    numbers: set[str] = set()
    art: dict[str, list] = {}
    same_number: set[str] = set()
    for c in sorted(every, key=lambda c: c["set"] != code):  # the wanted set's own first
        if c["set"] == code and c["collector_number"].lower() != number:
            numbers.add(c["collector_number"].lower())
        # A reprint in another set can have the same name, number and drawing.
        if c["set"] != code and c["collector_number"].lower().lstrip("0") == number.lstrip("0"):
            same_number.add(c["set"].upper())
            if c.get("set_name") and c["set_name"] != card.get("set_name"):
                same_number.add(c["set_name"])
        drawing, url = _drawing(c)
        if mine and drawing not in ("", mine) and url.startswith("https://"):
            name = photos.printing_file(c["set"], re.sub(r"\W", "_", c["collector_number"]))
            art.setdefault(drawing, [name, url, []])[2].append(name)
    face = (card.get("card_faces") or [card])[0]
    names = {
        photos._face(str(x.get(k) or "")) for x in (card, face) for k in ("name", "flavor_name")
    }
    return {
        "names": sorted(names - {""}),
        "details": details(card),
        "numbers": sorted(numbers),
        "same_number": sorted(same_number),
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
    # An entry kept from before other sets were read is asked again once, where they matter.
    old = old or bool(w.get("magic_names") and "same_number" not in got)
    if old and ask and db.get(REFUSED, 0) < time.time() - 3600:
        try:
            got = fetch(*key) | {"at": time.time()}
            db.put(name, got)
        except Exception as e:  # pylint: disable=broad-exception-caught
            log.warning("printings of %s %s not read: %s", *key, type(e).__name__)
            if getattr(e, "code", 0) in (403, 429):
                db.put(REFUSED, time.time())
            else:  # this card alone: asked again tomorrow, not for each of its listings
                got = NONE | (got or {}) | {"at": time.time() - (DAYS - 1) * 86400}
                db.put(name, got)
    return got if got and _is(w, got["names"]) else NONE


def named(w: dict, title: str, numbers: list[str]) -> str:
    """The other printing's number a title names, "" when it names a wanted one or none."""
    found = []
    for mark, text in TITLE_NO.findall(NOISE.sub(" ", title)):
        year = not mark and len(text) == 4 and text[:2] in ("19", "20")
        if (mark or len(text) > 2) and not year:  # "4 cards" and "PSA 10" are no number
            found.append(text.lstrip("0").lower())
    if any(n in _wanted(w) for n in found):
        return ""
    return next((n for n in found if n in numbers), "")


def _art(db: DB, s: Settings, w: dict, art: list[list], until: float) -> list[list[Path]]:
    """[the wanted art, the other drawings'] as files, or [] when not all of it is here in time."""
    skip = set(w.get("skip") or [])
    mine = [r for r in photos.refs_for(w, s.refs_dir) if r.name not in skip]
    key = own(w)
    ours = {photos.printing_file(key[0], n) for n in _wanted(w)} if key else set()
    folder = s.refs_dir / photos.PRINTS
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    for name, url, same in art if mine else []:
        if ours & set(same):
            continue
        f = folder / name
        if not f.is_file() and (
            time.monotonic() > until or db.get(REFUSED, 0) > time.time() - 3600
        ):
            return []
        try:
            if not photos._save(url, f):
                return []
        except Exception as e:  # pylint: disable=broad-exception-caught
            log.warning("%s not read: %s", name, type(e).__name__)
            if getattr(e, "code", 0) in (403, 429):
                db.put(REFUSED, time.time())
            return []
        out.append(f)
    return [mine, out] if out else []


def drawn(photo: Path, mine: list[Path], art: list[Path]) -> str | None:
    """The file name of the other drawing a photo shows, or "". It must beat the wanted art
    clearly, so a photo that shows neither well is left alone. None when one would not decode."""
    best = [photos.score(photo, r, photos.SIDE) for r in mine]
    top, near = max((photos.score(photo, f, photos.SIDE), f.name) for f in art)
    if min(best) < 0 or top < 0:
        return None
    return near if top >= photos.MATCH and top > photos.WRONG_PRINT * max(best) else ""


def _basis(w: dict, s: Settings) -> str:
    """What a verdict about a want rests on: a change to any of it asks again."""
    refs = [(p.name, p.stat().st_mtime_ns) for p in photos.refs_for(w, s.refs_dir) if p.exists()]
    return json.dumps([w.get(k) for k in ("set", "who", "id", "need", "cards", "skip")] + [refs])


def kept(db: DB) -> dict[str, int]:
    """{item: the want Luke put it back on}; one whose want is gone is anyone's again."""
    rows = db.all(
        "SELECT item_id, want_id FROM printing_checks WHERE basis = ? "
        "AND want_id IN (SELECT id FROM wants)",
        KEPT,
    )
    return {r["item_id"]: r["want_id"] for r in rows}


def free(db: DB, found: list[dict]) -> list[dict]:
    """What a sweep found, without a listing put back on another want while it ran."""
    back = kept(db)
    return [f for f in found if back.get(f["item_id"], f["want_id"]) == f["want_id"]]


def wrong(db: DB, s: Settings) -> dict[int, set[str]]:
    """{want: the items found to be another printing than it wants, or a slab whose label names
    another language or finish}, which its searches skip. One put back on a want stays there: no
    other want takes it."""
    wants = db.wants()
    out: dict[int, set[str]] = {w["_id"]: set() for w in wants}
    basis = {w["_id"]: _basis(w, s) for w in wants}
    for r in db.all(
        "SELECT * FROM printing_checks WHERE other != '' AND made > ?", time.time() - STANDS * 86400
    ):
        if basis.get(r["want_id"]) == r["basis"]:
            out[r["want_id"]].add(r["item_id"])
    for item, want_id in kept(db).items():
        for other in out.keys() - {want_id}:
            out[other].add(item)
    asks: dict[tuple, set[int]] = {}
    for w in wants:
        asks.setdefault((w.get("lang"), bool(w.get("foil"))), set()).add(w["_id"])
    for r in db.all(  # asked of the label as last read, so a want that changed is judged afresh
        "SELECT item_id, star, slab FROM listings WHERE kind = 'psa' AND json_extract(slab, '$.sure') "
        "AND (json_extract(slab, '$.lang') > '' OR json_extract(slab, '$.foil') = 0)"
    ):
        read = json.loads(r["slab"])
        for (lang, foil), ids in asks.items():
            if slab.for_another(slab.wrong(read, {"lang": lang, "foil": foil}, r["star"])):
                for i in ids:
                    out[i].add(r["item_id"])
    return out


def off_slab(c: sqlite3.Connection, item_id: str) -> None:
    """Take a slab off its want, not off the others: ``wrong`` keeps it off by its label. That
    also ends a Put back, which would keep it from them."""
    c.execute(  # "unwanted" also keeps its sale out of the sold prices here
        "UPDATE listings SET active = 0, deal = 0, "
        "art = json_object('verdict', 'unwanted', 'off', want_id) "
        "WHERE item_id = ? AND kind = 'psa'",
        (item_id,),
    )
    c.execute("DELETE FROM printing_checks WHERE item_id = ? AND basis = ?", (item_id, KEPT))


def taken_off(db: DB, s: Settings, want_id: int) -> list[dict]:
    """The listings kept off a want as another printing, newest first, each with a ``why``: those a
    search of the want would still take. One that ended or was blocked is not among them, nor any
    when the want is paused or owned."""
    w = db.want(want_id)
    if not w or not w["_enabled"]:
        return []
    rows = db.all(
        "SELECT l.*, c.other FROM listings l JOIN printing_checks c "
        "ON c.item_id = l.item_id AND c.want_id = l.want_id "
        "WHERE l.want_id = ? AND l.active = 0 "
        "AND l.last_run = (SELECT max(last_run) FROM listings WHERE item_id = l.item_id) "
        "AND c.other != '' AND c.basis = ? AND c.made > ? "
        "AND l.kind IN (SELECT value FROM json_each(?)) "
        "AND (l.auction = 0 OR l.ends IS NULL OR l.ends > ?) "
        "AND l.item_id NOT IN (SELECT item_id FROM blocked) "
        "AND l.item_id NOT IN "
        "(SELECT item_id FROM outcomes WHERE status IN ('sold', 'unsold', 'missing')) "
        "ORDER BY c.made DESC, l.item_id",
        want_id,
        _basis(w, s),
        time.time() - STANDS * 86400,
        json.dumps(sorted({k for k, _ in match.searches(w)})),
        dt.datetime.now().isoformat(timespec="minutes"),
    )
    return [dict(r) | {"why": _why(r["other"])} for r in rows]


def _why(other: str) -> str:
    """ "223" and "Final Fantasy" came from the title, "print-fic-4.jpg" from the photo."""
    m = re.fullmatch(r"print-(\w+?)-(.+)\.jpg", other)
    if m:  # the file name has "_" for the "-" of "2025-3"
        return f"The photo looks like {m[1].upper()} #{m[2].replace('_', '-').strip('-')}"
    return f"The title says {'#' * bool(re.fullmatch(r'[0-9]+[a-z]?', other))}{other}"


def put_back(db: DB, s: Settings, want_id: int, item_id: str) -> bool:
    """Luke says it is the wanted card: live again now, and no check takes it off this want again.
    It counts as seen by the last sweep, so one that is running does not retire it."""
    kinds = [r["kind"] for r in taken_off(db, s, want_id) if r["item_id"] == item_id]
    if not kinds:
        return False
    with db.tx() as c:
        back = c.execute(  # looked at again here: a sweep may have just recorded its sale
            "UPDATE listings SET active = 1, art = NULL, "
            "last_run = coalesce((SELECT max(id) FROM runs), last_run) "
            "WHERE item_id = ? AND want_id = ? AND kind IN (SELECT value FROM json_each(?)) "
            "AND item_id NOT IN (SELECT item_id FROM blocked) AND item_id NOT IN "
            "(SELECT item_id FROM outcomes WHERE status IN ('sold', 'unsold', 'missing'))",
            (item_id, want_id, json.dumps(kinds)),
        ).rowcount
        if not back:
            return False
        c.execute(
            "UPDATE printing_checks SET basis = ?, other = '' WHERE item_id = ? AND want_id = ?",
            (KEPT, item_id, want_id),
        )
    return True


def add_routes(app: FastAPI, db: DB, s: Settings) -> None:
    """The Put back button of a card's page."""

    @app.post("/wants/{want_id}/put-back/{item_id}")
    def back(request: Request, want_id: int, item_id: str) -> Any:
        card = pages.href("/", request.query_params, want=want_id)  # the page as it was
        if not put_back(db, s, want_id, item_id):
            raise pages.not_found("That listing is no longer taken off", "Open the card", card)
        return RedirectResponse(card, status_code=303)


def check(db: DB, s: Settings, deals: bool, *, selected: dict[int, dict] | None = None) -> int:
    """Take the live listings that are another printing off their want; returns how many. With
    ``deals``, only deals and slabs, which can send an alert. Every title is read each time, a photo
    once. One not read in time does not hold its alert: a slow Scryfall must not stop them."""
    wants = {w["_id"]: w for w in db.wants(enabled_only=True) if own(w)}
    wants.update({wid: w for wid, w in (selected or {}).items() if own(w)})
    db.run(  # live again, so found by another want or after the week: judged afresh
        "UPDATE listings SET art = NULL WHERE active = 1 AND json_extract(art, '$.off') IS NOT NULL"
    )
    rows = db.all(
        "SELECT item_id, kind, want_id, title, img FROM listings WHERE active = 1 "
        "AND item_id NOT LIKE 'tcg%' AND item_id NOT LIKE 'ct%' AND (? = 0 OR deal = 1 OR kind = 'psa') "
        "ORDER BY deal DESC, random()",  # photos that fail must not hold up the rest each time
        int(deals),
    )
    seen = {
        (r["item_id"], r["want_id"]): (r["basis"], r["img"])
        for r in db.all(  # a set gains drawings: compared again when they are read again
            "SELECT * FROM printing_checks WHERE other = '' AND made > ?",
            time.time() - DAYS * 86400,
        )
    }
    back = kept(db)
    until, gone = time.monotonic() + (BEFORE if deals else AFTER), 0
    basis = {i: _basis(w, s) for i, w in wants.items()}
    files: dict[int, list[list[Path]]] = {}
    for r in rows:
        wid = r["want_id"]
        if wid not in wants or back.get(r["item_id"]) == wid:
            continue
        w, look = wants[wid], time.monotonic() < until
        about = others(db, w, ask=look)
        other: str | None = named(w, r["title"], about["numbers"])
        if not other:
            other = match.other_magic_set(w, r["title"], about.get("same_number", []))
        if not other:
            if not look or seen.get((r["item_id"], wid)) == (basis[wid], r["img"]):
                continue
            if wid not in files:
                files[wid] = _art(db, s, w, about["art"], until)
            if not files[wid]:
                continue
            with tempfile.TemporaryDirectory() as tmp:
                photo = photos.download(photos.upgrade(r["img"] or ""), Path(tmp) / "photo.jpg")
                other = drawn(photo, *files[wid]) if photo else None
            if other is None:
                continue
        with db.tx() as c:
            c.execute(
                "INSERT OR REPLACE INTO printing_checks (item_id, want_id, basis, img, other, made) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (r["item_id"], wid, basis[wid], r["img"], other, time.time()),
            )
            if other:
                c.execute(  # "unwanted" also keeps its sale out of the sold prices here
                    "UPDATE listings SET active = 0, deal = 0, art = ? "
                    "WHERE item_id = ? AND kind = ?",
                    (json.dumps({"verdict": "unwanted", "off": wid}), r["item_id"], r["kind"]),
                )
        gone += bool(other)
    return gone
