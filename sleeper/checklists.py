"""Whole sub-sets of a set (a set's special printings: FIN Surge foils #519-550), so the Wants
page can show every card of one, in order, and which are held, wanted or still missing.

The sub-sets are in checklists.json: {franchise, title, cards: [{set, n, name, img}]}, the
pictures Scryfall's. `python -m sleeper.checklists DEFS.json` fills in each card's name and
picture from Scryfall and writes the file; DEFS.json is the same shape with set, n and name.
"""

from __future__ import annotations

import functools
import json
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path

from . import grading
from .cards import pills
from .db import DB
from .export import print_set

FILE = Path(__file__).with_name("checklists.json")
# the collector number a want names: "FIN #0543", "#551a", "RFIN #J2"
NUMBER = re.compile(r"#\s*0*([0-9]+[a-z]?|[a-z]\d+)\b", re.I)
# a held copy's words on its card; "Raw" alone would read as the listing's own kind on Deals
RAW, AWAY, SLAB = "Have raw", "In grading", "Have slab"
WORDS = {"To submit": RAW, "In grading": AWAY, "Graded": SLAB}


@functools.cache
def load() -> list[dict]:
    return json.loads(FILE.read_text(encoding="utf-8")) if FILE.exists() else []


def key(w: dict) -> tuple[str, str] | None:
    """(print set, collector number) of the card a want names, or None where it names none."""
    who = str(w.get("who") or "")
    m = NUMBER.search(who)
    if not m:
        return None
    # "RFIN #J2", which print_set misses; only a code the sub-sets use, not "CLOUD #564"
    code = re.search(r"\b([A-Z][A-Z0-9]{2,4})\s*#", who)
    known = {c["set"].upper() for sub in load() for c in sub["cards"]}
    use = code.group(1) if code and code.group(1) in known else print_set(w)
    return (use.upper(), m.group(1).lower())


def loose(db: DB) -> dict[tuple[str, str], str]:
    """(print set, number) -> the mark of my copy furthest along, for copies in Grading that are
    linked to no want: a card held but not wanted still counts in its sub-set."""
    order = (grading.TO_SUBMIT, grading.IN_GRADING, grading.GRADED)
    best: dict[tuple[str, str], str] = {}
    for r in db.all(
        "SELECT set_name, number, state FROM grading_cards WHERE owner = ? AND "
        "(want_id IS NULL OR want_id NOT IN (SELECT id FROM wants))",
        grading.ME,
    ):
        code = grading.PRINT_SETS.get(str(r["set_name"] or "").lower(), "").upper()
        if code and r["state"] in order:
            k = (code, str(r["number"] or "").lstrip("0").lower())
            if order.index(r["state"]) >= order.index(best.get(k, grading.TO_SUBMIT)):
                best[k] = r["state"]
    return {k: WORDS[grading.STATE_WORDS[v]] for k, v in best.items()}


def view(  # pylint: disable=too-many-arguments,too-many-locals
    wants: list[dict],
    held: dict[int, str],
    owned: Mapping[int, dict],
    tile,
    ask: Mapping[str, str],
    copies: Mapping[tuple[str, str], str] | None = None,
) -> list[tuple[str, list[tuple[str, list[dict]]]]]:
    """The Wants page's Cards view: (franchise, [(sub-set title, tiles)]) in the order the wants
    come. A sub-set shows whole once one of its cards is wanted or held; ``ask`` (the page's
    query) with "only" keeps only those cards, with "marks=off" leaves the marks out. A want in
    no sub-set shown goes under its print set, after the sub-sets.

    ``wants`` is every want to show, owned ones included; ``held`` for each want the word of its copy
    furthest along, ``owned`` the ids in Owned; ``tile(w)`` the tile of a want. A tile's caption is
    its mark: Have raw, In grading or Have slab; a card that is not a want is closed (shown faded)
    unless ``copies`` (from ``loose``) marks a copy of it held."""
    copies = copies or {}
    full, marks = not ask.get("only"), ask.get("marks") != "off"
    # a set picked: copies mark the cards of a sub-set its wants open, and open none themselves
    opens = not ask.get("set")

    def want_tile(w: dict, also: str = "") -> dict:
        word = furthest(mark(w["_id"], held, owned), also)
        t = tile(w)
        # an owned card is switched off, but it is held: only a paused want is faded
        return t | {"caption": word if marks else "", "closed": t["closed"] and not word}

    by_key: dict[tuple[str, str], list[dict]] = {}
    for w in wants:
        if k := key(w):
            by_key.setdefault(k, []).append(w)
    shown, out = set(), {}  # type: ignore[var-annotated]
    for sub in load():
        ks = [(c["set"].upper(), c["n"].lower()) for c in sub["cards"]]
        cards = [(c, by_key.get(k, []), copies.get(k, "")) for c, k in zip(sub["cards"], ks)]
        if not any(ws or (word and opens) for _, ws, word in cards):
            continue
        tiles, held_n = [], 0
        for c, ws, word in cards:
            words = [furthest(mark(w["_id"], held, owned), word) for w in ws] or [word]
            held_n += any(words)
            for w in ws:  # a foil and a plain want for one card: both shown
                shown.add(w["_id"])
                t = want_tile(w, word)
                tiles.append(t | {"pic": t["pic"] or c.get("img", "")})  # no art kept: Scryfall's
            if not ws and word:
                tiles.append(missing(c) | {"closed": False, "caption": word if marks else ""})
            elif not ws and full:
                tiles.append(missing(c))
        if ask.get("sort") == "name":
            tiles.sort(key=lambda t: t["name"].lower())
        title = f"{sub['title']} · {held_n} of {len(cards)} held"
        out.setdefault(sub["franchise"], []).append((title, tiles))
    rest = {}  # type: ignore[var-annotated]
    for w in wants:
        if w["_id"] not in shown:
            t = want_tile(w, copies.get(key(w) or ("", ""), ""))
            ps = print_set(w)  # a Pokemon "58/217" gives a number, not a code
            head = ps if ps and not ps.isdigit() else w.get("set") or "No set"
            rest.setdefault(t["franchise"], {}).setdefault(head, []).append(t)
    order = sorted(
        dict.fromkeys([tile(w)["franchise"] for w in wants] + list(out)), key=lambda f: f == "Other"
    )
    # a want of one franchise whose card is in another's sub-set leaves its own empty: no heading
    return [
        (fr, subs) for fr in order if (subs := out.get(fr, []) + list(rest.get(fr, {}).items()))
    ]


def cut(subs: list, wants: list[dict], only: bool) -> tuple[list, list]:
    """What ``view`` gave, as the page's two views draw it: (franchise, sub-sets of tiles) for the
    cards, the marks as pills, and (franchise, how many wants, sub-sets of wants) for the table,
    which lists ``wants`` alone. ``only`` keeps the tiles of those too: no gaps and no unlinked
    copies. Cut after the sub-sets are counted, so "5 of 41 held" stays true of the sub-set."""
    by_id = {f"want-{w['_id']}": w for w in wants}
    tiles, groups = [], []
    for name, parts in subs:
        rows = [(title, [by_id[t["id"]] for t in ts if t["id"] in by_id]) for title, ts in parts]
        if rows := [x for x in rows if x[1]]:
            groups.append((name, sum(len(ws) for _, ws in rows), rows))
        drawn = [
            (
                title,
                [t | {"caption": pills(t["caption"])} for t in ts if not only or t["id"] in by_id],
            )
            for title, ts in parts
        ]
        if drawn := [x for x in drawn if x[1]]:
            tiles.append((name, drawn))
    return tiles, groups


def mark(want_id: int, held: Mapping[int, str], owned: Mapping[int, dict]) -> str:
    word = WORDS.get(held.get(want_id, ""), "")
    if want_id in owned:  # "Raw x2" too
        raw = str(owned[want_id].get("grade")).lower().startswith("raw")
        return furthest(word, RAW if raw else SLAB)
    return word


def marker(db: DB, held: Mapping[int, str]) -> Callable[[dict], str]:
    """The mark of any want, as the Cards view of Wants gives it: for Deals and the Wants table."""
    own, copies = db.owned(), loose(db)
    said: dict[int, str] = {}  # a want has many listings, and key() is slow

    def of(w: dict) -> str:
        if w["_id"] not in said:
            copy = copies.get(key(w) or ("", ""), "")
            said[w["_id"]] = furthest(mark(w["_id"], held, own), copy)
        return said[w["_id"]]

    return of


def furthest(*words: str) -> str:
    """The mark furthest along of several: a slab, then in grading, then raw."""
    rank = ["", RAW, AWAY, SLAB]
    return max(words, key=rank.index)


def missing(c: dict) -> dict:
    """A card of a sub-set that is not a want: its picture faded, and a link to its Scryfall page."""
    return {
        "id": f"card-{c['set'].lower()}-{c['n'].lower()}",
        "href": f"https://scryfall.com/card/{c['set'].lower()}/{c['n'].lower()}",
        "name": f"{c['name']} {c['set']} #{c['n']}",
        "pic": c.get("img", ""),
        "closed": True,
        "q": f"{c['name']} {c['set']} {c['n']} #{c['n']}".lower(),
        "caption": "",
    }


def build(defs: Path) -> None:
    """Fill each card's name and picture from Scryfall and write checklists.json."""
    subs = json.loads(defs.read_text(encoding="utf-8"))
    for sub in subs:
        filled = []
        for c in sub["cards"]:
            url = f"https://api.scryfall.com/cards/{c['set'].lower()}/{c['n'].lower()}"
            req = urllib.request.Request(url, headers={"User-Agent": "sleeper/1", "Accept": "*/*"})
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    card = json.load(r)
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
                card = {}  # not on Scryfall by that number: kept with the name given, no picture
            faces = card.get("card_faces") or [{}]
            img = (card.get("image_uris") or faces[0].get("image_uris") or {}).get("normal", "")
            filled.append({**c, "name": card.get("name", c.get("name", "")), "img": img})
            time.sleep(0.1)  # Scryfall asks for no more than ten requests a second
        sub["cards"] = filled
        print(sub["title"], len(filled))
    FILE.write_text(json.dumps(subs, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    build(Path(sys.argv[1]))
