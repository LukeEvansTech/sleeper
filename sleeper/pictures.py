"""Listing photos kept on the volume, so a page or the phone loads them from here and not from
eBay each time. A sweep downloads each live listing's photo once, at the size the pages show."""

import datetime as dt
import re
import time
from pathlib import Path

from fieldkit import images

from .db import DB

SIZE = 500  # the largest a page or the phone draws; the enlarged view still asks eBay
PER_SWEEP = 300  # a first sweep must not spend its time on thousands of photos
SECONDS = 60.0  # nor hold the alerts that follow it: the rest wait for the next sweep
MISSES = 5  # this many failures in a row is an outage, not a bad photo
DAYS = 7  # a listing no longer live keeps its photo this long, for Ended


def sized(src: str, size: int = SIZE) -> str:
    """An eBay photo address at another size; any other address as it is."""
    return re.sub(r"s-l\d+\.", f"s-l{size}.", src or "")


def url(r: dict, size: int = SIZE) -> str:
    """Where to load a listing's photo: the kept copy, else eBay's at ``size``."""
    return f"/img/{r['pic']}" if r.get("pic") else sized(r.get("img") or "", size)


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
    return kept


def prune(db: DB, img_dir: Path) -> int:
    """Remove the photos of listings that stopped being live more than ``DAYS`` ago, so the
    volume does not fill; returns how many files went. Such a listing loads eBay's again."""
    old = (dt.datetime.now() - dt.timedelta(days=DAYS)).isoformat(timespec="seconds")
    db.run("UPDATE listings SET pic = '' WHERE pic != '' AND active = 0 AND last_seen < ?", old)
    held = {r["pic"] for r in db.all("SELECT DISTINCT pic FROM listings WHERE pic != ''")}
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
