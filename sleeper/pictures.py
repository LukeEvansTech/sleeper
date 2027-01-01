"""Listing photos kept on the volume, so a page or the phone loads them from here and not from
eBay each time. A sweep downloads each live listing's photo once, at the size the pages show."""

import datetime as dt
import hashlib
import json
import logging
import re
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fieldkit import images

from . import match, photos, slab, slab_art
from .db import DB

log = logging.getLogger(__name__)

SIZE = 500  # the largest a page or the phone draws; the enlarged view still asks eBay
PER_SWEEP = 300  # a first sweep must not spend its time on thousands of photos
SECONDS = 60.0  # nor hold the alerts that follow it: the rest wait for the next sweep
MISSES = 5  # this many failures in a row is an outage, not a bad photo
DAYS = 7  # a listing no longer live keeps its photo this long, for Ended
SMALL = 600  # the longest side of a card's art in a grid; the full file is some 200 KB a card
FULL = 1600  # eBay's largest photo
GALLERY_SECONDS = 60.0  # full galleries come after the alerts, with their own minute
NAME = re.compile(r"^[A-Za-z0-9_.-]{1,120}$")


def sized(src: str, size: int = SIZE) -> str:
    """An eBay photo address at another size; any other address as it is."""
    return re.sub(r"s-l\d+\.", f"s-l{size}.", src or "")


def with_card_art(rows: list[dict], refs_dir: Path) -> list[dict]:
    """Show a single selected drawing on CardTrader tiles, never as a seller photo."""
    missing = [r for r in rows if r["item_id"].startswith("ct") and not r.get("img")]
    # Look up the art once per printing, even when it has hundreds of offers.
    wants = {r["want_id"]: r["want"] for r in missing}
    thumbs = photos.thumbs(list(wants.values()), refs_dir)
    for r in missing:
        thumb = thumbs.get(r["want_id"])
        if thumb and thumb["kept"] == 1 and NAME.fullmatch(thumb["name"]):
            r["card_art"] = f"/small/{thumb['name']}"
    return rows


def with_official_art(rows: list[dict], refs_dir: Path) -> list[dict]:
    """Draw a listing as its card's official art, only where the photo check matched the two: any
    other listing keeps the seller's photo, which may show a different card. A slab is drawn in its
    case, and an unclear check is enough for one: glare and the case itself spoil many of them."""
    wanted: dict[int, set[str]] = {}  # the art of each want, read once however many listings it has
    for r in rows:
        # A verdict is kept when the seller changes the photo, and when another want takes the listing.
        psa, verdict = r["kind"] == "psa", r["artd"].get("verdict")
        if not (verdict == "match" or psa and verdict == "unclear") or r.get("changed_photo"):
            continue
        w = r["want"]
        if w["_id"] not in wanted:
            names = {p.name for p in photos.refs_for(w, refs_dir)}
            wanted[w["_id"]] = names - set(w.get("skip") or [])
        name = r["artd"].get("ref")
        grade = match.grade_of(r["star"])
        if psa and (grade not in slab_art.WORDS or _not_that_slab(r)):
            continue  # not in WORDS: a title's "PSA 9.5", which PSA does not give
        if name in wanted[w["_id"]] and NAME.fullmatch(name):
            r["official"] = f"/slab/{w['_id']}/{grade}/{name}" if psa else f"/small/{name}"
    return rows


def _not_that_slab(r: dict) -> bool:
    """Did the label check see a bare card, or a label that is not the grade being sold?"""
    read = json.loads(r.get("slab") or "{}")
    if read.get("hold") or not read.get("sure"):  # no sure read yet says nothing against it
        return bool(read.get("hold"))
    other = slab.grade_of(read) not in (None, float(match.grade_of(r["star"])))
    return other or bool(slab.wrong(read, r["want"], r["star"]))


def url(r: dict, size: int = SIZE) -> str:
    """A listing thumbnail. CardTrader has official art when there is no seller photo."""
    if r.get("official"):
        return r["official"]
    if r.get("pic"):
        return f"/img/{r['pic']}"
    return sized(r.get("img") or "", size) or r.get("card_art", "")


def original(src: str) -> str:
    """A reference thumbnail has a full local counterpart. Other art keeps its address."""
    if src.startswith("/small/"):
        return "/refs/" + src.removeprefix("/small/")
    return src


def preview(r: dict) -> str:
    """Enlarge the photo shown, even when the small copy came from the local cache."""
    src = r.get("img") or ""
    if src.startswith(("https://", "http://")):
        return sized(src, FULL)
    return original(r.get("card_art", ""))


def keep(db: DB, img_dir: Path, limit: int = PER_SWEEP) -> int:
    """Download the photos of live listings that have none kept, deals first; returns how many
    were kept. It stops at ``SECONDS`` or ``MISSES`` failures in a row. One that cannot be fetched
    is tried again in a later sweep, in a shuffled order so it never holds up the rest."""
    prune(db, img_dir)
    rows = db.all(
        "SELECT item_id, kind, img FROM listings WHERE active = 1 AND pic = '' "
        "AND img LIKE 'http%' ORDER BY deal DESC, random() LIMIT ?",
        limit,
    )
    kept = misses = 0
    until = time.monotonic() + SECONDS
    for r in rows:
        if misses >= MISSES or time.monotonic() > until:
            break
        name = images.download(sized(r["img"]), img_dir)
        misses = 0 if name else misses + 1
        if name:
            db.run(
                "UPDATE listings SET pic = ? WHERE item_id = ? AND kind = ? AND img = ?",
                name,
                r["item_id"],
                r["kind"],
                r["img"],
            )
            kept += 1
    log.info("galleries kept: %d", keep_galleries(db, img_dir))
    return kept


def full(url: str, img_dir: Path) -> str:
    """One photo saved byte for byte, as eBay sends it, so a card can be judged for grading; the
    file's name, or '' when it cannot be fetched or is not an image."""
    try:
        raw = images.fetch(url)
        if raw[:3] != b"\xff\xd8\xff":  # not a JPEG: kept as one, so it is served as what it is
            return images.store(raw, img_dir, max_side=FULL)
    except Exception:  # pylint: disable=broad-exception-caught  # tried again next sweep
        return ""
    if images.as_jpeg(raw) is None:
        return ""
    name = f"{hashlib.sha256(raw).hexdigest()[:24]}-full.jpg"
    path = img_dir / name
    if not path.exists():
        tmp = path.with_suffix(f".{threading.get_ident()}.part")
        try:
            tmp.write_bytes(raw)
            tmp.replace(path)  # whole or not at all
        except OSError:  # a full volume: no half file left behind
            tmp.unlink(missing_ok=True)
            return ""
    return name


def keep_galleries(db: DB, img_dir: Path) -> int:
    """Download every photo of each live deal at eBay's largest, kept as sent; returns how many
    listings got theirs. A listing with a photo that fails is tried whole in a later sweep.
    shortcut: deals only, so the volume holds them; grow it before widening."""
    rows = db.all(
        "SELECT item_id, kind, gallery FROM listings WHERE active = 1 AND deal = 1 "
        "AND gallery NOT IN ('', '[]') AND gallery_pics = '' "
        "AND coalesce(json_extract(art, '$.verdict'), '') != 'differs' ORDER BY random()"
    )
    kept = misses = 0
    until = time.monotonic() + GALLERY_SECONDS
    img_dir.mkdir(parents=True, exist_ok=True)
    for r in rows:
        if misses >= MISSES or time.monotonic() > until:
            break
        names = []
        for u in json.loads(r["gallery"]):
            if time.monotonic() > until:  # out of time mid-listing: it goes whole next sweep
                return kept
            names.append(full(u, img_dir))
        if not all(names):
            misses += 1
            continue
        misses = 0
        db.run(
            "UPDATE listings SET gallery_pics = ? WHERE item_id = ? AND kind = ? AND gallery = ?",
            json.dumps(names),
            r["item_id"],
            r["kind"],
            r["gallery"],
        )
        kept += 1
    return kept


def gallery(r: dict) -> list[str]:
    """Where to load each of a listing's photos at full size: the kept copies, else eBay's."""
    kept = json.loads(r.get("gallery_pics") or "[]")
    return [f"/img/{n}" for n in kept] or json.loads(r.get("gallery") or "[]")


def prune(db: DB, img_dir: Path) -> int:
    """Remove the photos of listings that stopped being live more than ``DAYS`` ago, so the
    volume does not fill; returns how many files went. Such a listing loads eBay's again."""
    old = (dt.datetime.now() - dt.timedelta(days=DAYS)).isoformat(timespec="seconds")
    db.run(
        "UPDATE listings SET pic = '', gallery_pics = '' "
        "WHERE (pic != '' OR gallery_pics != '') AND active = 0 AND last_seen < ?",
        old,
    )
    held = {r["pic"] for r in db.all("SELECT DISTINCT pic FROM listings WHERE pic != ''")}
    for r in db.all("SELECT gallery_pics FROM listings WHERE gallery_pics != ''"):
        held.update(json.loads(r["gallery_pics"]))
    gone = 0
    for f in img_dir.glob("*.jpg"):
        # an hour's grace: a file just written may not have its row yet
        try:
            if f.name not in held and time.time() - f.stat().st_mtime > 3600:
                f.unlink()
                gone += 1
        except OSError:  # already gone
            pass
    return gone


def size(img_dir: Path) -> int:
    """Bytes the kept photos take on the volume."""
    total = 0
    for f in img_dir.glob("*.jpg"):
        try:
            total += f.stat().st_size
        except OSError:  # removed by a sweep's prune while this was counting
            pass
    return total


def add_art(app: FastAPI, db: DB, refs_dir: Path, small_dir: Path) -> None:
    """GET /small/<name>: a card's official art shrunk for a grid of hundreds, made on first
    asking and again when the art file is newer. The full file stays at /refs/<name>.
    GET /slab/<want>/<grade>/<name>: the same art drawn as a PSA slab of that grade."""

    @app.get("/small/{name}")
    def small(request: Request, name: str):
        src, out = refs_dir / name, small_dir / f"{name}.jpg"
        if not NAME.match(name) or not src.is_file():
            raise HTTPException(404, "no such image")
        if not out.is_file() or out.stat().st_mtime < src.stat().st_mtime:
            made = images.as_jpeg(src.read_bytes(), SMALL)
            if made is None:
                raise HTTPException(404, "no such image")
            small_dir.mkdir(parents=True, exist_ok=True)
            tmp = out.with_suffix(f".{threading.get_ident()}.part")  # one a request
            tmp.write_bytes(made)
            tmp.replace(out)  # whole or not at all: two phones may ask at once
        return images.response(request, out, max_age=86400, media_type="image/jpeg")

    @app.get("/slab/{want_id}/{grade}/{name}")
    def slab_picture(want_id: int, grade: str, name: str):
        src, want = refs_dir / name, db.want(want_id)
        if not want or grade not in slab_art.WORDS or not NAME.match(name) or not src.is_file():
            raise HTTPException(404, "no such image")
        # shortcut: drawn on each asking (70 ms), keep files as /small does if slabs fill a page
        made = slab_art.draw(src, want["who"], grade)
        if made is None:
            raise HTTPException(404, "no such image")
        return Response(
            made, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"}
        )
