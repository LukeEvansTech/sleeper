"""A Magic listing of another printing of the wanted card, found by the number in its title or by
the drawing in its photo, and blocked.

The words of a want often fit every printing of its card: "Surge Foil" sells the $4 Terra #223 beside the
$400 borderless #212. Scryfall says which numbers a card has in the set and which drawing each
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

from . import match, photos
from .config import Settings
from .db import DB
from .pricecharting import MTG_NO

log = logging.getLogger(__name__)

DAYS = 30  # a set gains printings for a while after its release
MOST_ART = 12  # drawings compared; a card reprinted for decades has more
BEFORE = 60.0  # seconds for the photos of deals and slabs, which hold the alerts
AFTER = 180.0  # for every other listing's, after the alerts; what is left waits for a sweep
PAUSE = 1.0  # between Scryfall calls: it refuses after some 50 at three a second, then bans
REFUSED = "printings_refused"  # kv: when Scryfall last refused; nothing is asked for an hour
NONE: dict = {"numbers": [], "art": []}
# a collector number as a title writes it; not a price, a part of a word, a ratio or a quantity
TITLE_NO = re.compile(r"(?<![\w$.,/])(#?)(\d{1,4})(?![\w%]|[.,/]\d)")


def own(w: dict) -> tuple[str, str] | None:
    """(set code, collector number) of a Magic want named "Terra FIC #212", else None."""
    if w.get("set") in ("PKM", "DBS", *photos.UA_TAGS):
        return None
    m = MTG_NO.search(w.get("who") or "")
    return (m[1].lower(), m[2].lstrip("0").lower()) if m else None


def _drawing(card: dict) -> tuple[str, str]:
    face = (card.get("card_faces") or [card])[0]
    uris = card.get("image_uris") or face.get("image_uris") or {}
    return card.get("illustration_id") or face.get("illustration_id") or "", uris.get("large", "")


def fetch(code: str, number: str, who: str) -> dict:
    """{"numbers": the card's other numbers in the set, "art": [[file name, address]], one for each
    drawing this printing does not carry}; both empty when Scryfall has no such card or the
    number is another card's."""
    try:
        card = json.loads(photos._get(f"{photos.MTG_API}/{code}/{number}"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return NONE
        raise
    time.sleep(PAUSE)
    face = (card.get("card_faces") or [card])[0]
    names = {
        photos._face(str(x.get(k) or "")) for x in (card, face) for k in ("name", "flavor_name")
    }
    if not any(n and n in photos._face(who) for n in names):
        return NONE
    every = json.loads(photos._get(card["prints_search_uri"]))["data"]
    time.sleep(PAUSE)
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
    return {"numbers": sorted(numbers), "art": list(art.values())[:MOST_ART]}


def others(db: DB, w: dict, ask: bool = True) -> dict:
    """``fetch`` for a want, kept for ``DAYS``; empty for a want that is not a Magic printing, or
    when it is not kept yet and ``ask`` is off or Scryfall refused in the last hour."""
    key = own(w)
    if not key:
        return NONE
    name = f"printings:{key[0]}:{key[1]}"
    had = db.get(name, None)
    if had and had["at"] > time.time() - DAYS * 86400:
        return had
    if not ask or db.get(REFUSED, 0) > time.time() - 3600:
        return had or NONE
    try:
        got = fetch(*key, w["who"]) | {"at": time.time()}
    except Exception as e:  # pylint: disable=broad-exception-caught
        log.warning("printings of %s %s not read: %s", *key, type(e).__name__)
        if getattr(e, "code", 0) in (403, 429):
            db.put(REFUSED, time.time())
        return had or NONE  # asked again by a later sweep
    db.put(name, got)
    return got


def named(w: dict, title: str, numbers: list[str]) -> str:
    """The other printing's number a title names, "" when it names the wanted one or none. A number
    the want itself mentions (its pattern, its card list) is wanted too."""
    key = own(w)
    if not key:
        return ""
    said = " ".join(str(w.get(k) or "") for k in ("who", "need", "cards", "q", "rawq"))
    wanted = {n.lstrip("0") for n in re.findall(r"\d+", said)} | {key[1]}
    found = []
    for mark, digits in TITLE_NO.findall(title):
        year = not mark and len(digits) == 4 and digits[:2] in ("19", "20")
        if (mark or len(digits) > 2) and not year:  # "4 cards" and "PSA 10" are no number
            found.append(digits.lstrip("0"))
    if any(n in wanted for n in found):
        return ""
    return next((n for n in found if n in numbers), "")


def drawn(w: dict, photo: Path, art: list[list[str]], refs_dir: Path) -> str:
    """The file name of the other drawing a photo shows, or "". It must beat the wanted art
    clearly, so a photo that shows neither well is left alone."""
    skip = set(w.get("skip") or [])
    mine = [r for r in photos.refs_for(w, refs_dir) if r.name not in skip]
    if not mine or not art:
        return ""
    folder = refs_dir / photos.PRINTS
    folder.mkdir(parents=True, exist_ok=True)
    files = [folder / name for name, url in art if photos._save(url, folder / name)]
    if not files:
        return ""
    top, near = max((photos.score(photo, f, photos.SIDE), f.name) for f in files)
    best = max(photos.score(photo, r, photos.SIDE) for r in mine)
    return near if top >= photos.MATCH and top > photos.WRONG_PRINT * best else ""


def _block(db: DB, r: dict, why: str) -> None:
    with db.tx() as c:
        c.execute(
            "INSERT OR REPLACE INTO blocked (item_id, reason) VALUES (?, ?)", (r["item_id"], why)
        )
        c.execute(
            "UPDATE listings SET active = 0, deal = 0 WHERE item_id = ?",
            (r["item_id"],),
        )


def _spare(db: DB, x: dict, r: dict, other: str) -> bool:
    """Would another want take this listing, going by the same checks?"""
    about = others(db, x, ask=False)
    return (
        match.keep(x, r["kind"], r["title"], r["title"])
        and not named(x, r["title"], about["numbers"])
        and other not in [name for name, _ in about["art"]]
    )


def check(db: DB, s: Settings, deals: bool) -> int:
    """Block the live listings that are another printing; returns how many. With ``deals``, only
    deals and slabs, which can send an alert. Every title is read each time, a photo once. A
    listing another want would take is left alone: it belongs there."""
    wants = {w["_id"]: w for w in db.wants(enabled_only=True) if own(w)}
    rows = db.all(
        "SELECT item_id, kind, want_id, title, img FROM listings l WHERE active = 1 "
        "AND item_id NOT LIKE 'tcg%' AND (? = 0 OR deal = 1 OR kind = 'psa') "
        "ORDER BY deal DESC, first_seen DESC",
        int(deals),
    )
    seen = {
        (r["item_id"], r["want_id"]) for r in db.all("SELECT item_id, want_id FROM printing_checks")
    }
    until, gone = time.monotonic() + (BEFORE if deals else AFTER), 0
    for r in rows:
        w = wants.get(r["want_id"])
        if not w:
            continue
        about = others(db, w, ask=time.monotonic() < until)
        other, why = "", ""
        number = named(w, r["title"], about["numbers"])
        if number:
            why = f"another printing: #{number}"
        elif (r["item_id"], w["_id"]) not in seen and about["art"] and time.monotonic() < until:
            with tempfile.TemporaryDirectory() as tmp:
                photo = photos.download(photos.upgrade(r["img"] or ""), Path(tmp) / "photo.jpg")
                if photo is None:
                    continue
                other = drawn(w, photo, about["art"], s.refs_dir)
            why = f"another printing: {Path(other).stem[6:]}" if other else ""
            db.run(
                "INSERT OR IGNORE INTO printing_checks (item_id, want_id) VALUES (?, ?)",
                r["item_id"],
                w["_id"],
            )
        if why and not any(
            x["_id"] != w["_id"] and _spare(db, x, r, other) for x in wants.values()
        ):
            _block(db, r, why)
            gone += 1
    return gone
