"""Listing photos kept on the volume, so a page or the phone loads them from here and not from
eBay each time. A sweep downloads each live listing's photo once, at the size the pages show."""

import re
from pathlib import Path

from fieldkit import images

from .db import DB

SIZE = 500  # the largest a page or the phone draws; the enlarged view still asks eBay
PER_SWEEP = 300  # a first sweep must not spend its time on thousands of photos


def sized(src: str, size: int = SIZE) -> str:
    """An eBay photo address at another size; any other address as it is."""
    return re.sub(r"s-l\d+\.", f"s-l{size}.", src or "")


def url(r: dict, size: int = SIZE) -> str:
    """Where to load a listing's photo: the kept copy, else eBay's at ``size``."""
    return f"/img/{r['pic']}" if r.get("pic") else sized(r.get("img") or "", size)


def keep(db: DB, img_dir: Path, limit: int = PER_SWEEP) -> int:
    """Download the photos of live listings that have none kept, deals and the newest first;
    returns how many were kept. One that cannot be fetched is tried again next sweep."""
    # shortcut: a retired listing's file stays on the volume, sweep them out if the disk fills
    rows = db.all(
        "SELECT item_id, kind, img FROM listings WHERE active = 1 AND pic = '' "
        "AND img LIKE 'http%' ORDER BY deal DESC, first_seen DESC LIMIT ?",
        limit,
    )
    kept = 0
    for r in rows:
        name = images.download(sized(r["img"]), img_dir)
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
