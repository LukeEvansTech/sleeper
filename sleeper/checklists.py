"""Whole sub-sets of a set (a set's special printings: FIN Surge foils #519-550), so the Wants
page can show every card of one, in order, and which are held, wanted or still missing.

The sub-sets are in checklists.json: {franchise, title, cards: [{set, n, name, img}]}, the
pictures Scryfall's. `python -m sleeper.checklists DEFS.json` fills in each card's name and
picture, and what its badges say ("details"), from Scryfall and writes the file; DEFS.json is the
same shape with set, n and name.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from pathlib import Path

from fieldkit import images

from . import config, grading, groups, printing_data, printings
from .cards import OTHER, of, pills
from .db import DB
from .export import print_set
from .printing_data import FILE, load

ART = "https://cards.scryfall.io/"
# the collector number a want names: "FIN #0543", "#551a", "RFIN #J2", "PPRO #2025-1"
NUMBER = re.compile(r"#\s*0*([0-9]+(?:-\d+|[a-z])?|[a-z]\d+)\b", re.I)
# a held copy's words on its card; "Raw" alone would read as the listing's own kind on Deals
RAW, AWAY, SLAB = "Have raw", "In grading", "Have slab"
WORDS = {"To submit": RAW, "In grading": AWAY, "Graded": SLAB}


def art_name(url: str) -> str:
    """A new revision in Scryfall's query string gets a new file and phone cache entry."""
    return f"checklist-{hashlib.sha256(url.encode()).hexdigest()[:24]}.jpg"


def cache_art(refs_dir: Path) -> None:
    """Keep the bundled checklist pictures once, outside page requests and sweeps."""

    def valid(raw: bytes) -> bool:
        return raw.startswith(b"\xff\xd8\xff") and images.as_jpeg(raw) is not None

    refs_dir.mkdir(parents=True, exist_ok=True)
    missing_art = []
    for sub in load():
        for card in sub["cards"]:
            url = card.get("img", "")
            if not url.startswith(ART):
                continue
            dest = refs_dir / art_name(url)
            if dest.is_file() and valid(dest.read_bytes()):
                continue
            time.sleep(1)
            try:
                raw = images.fetch(url)
            except urllib.error.HTTPError as exc:
                if exc.code != 404:
                    raise
                raw = b""
            if not valid(raw):
                missing_art.append(f"{card['set']} #{card['n']}")
                continue
            with tempfile.TemporaryDirectory(dir=refs_dir) as folder:
                tmp = Path(folder) / dest.name
                tmp.write_bytes(raw)
                tmp.replace(dest)
    if missing_art:
        raise ValueError(f"Missing or invalid checklist art for {', '.join(missing_art)}")


def key(w: dict) -> tuple[str, str] | None:
    """(print set, collector number) of the card a want names, or None where it names none."""
    who = str(w.get("who") or "")
    m = NUMBER.search(who)
    if not m:
        return None
    # "RFIN #J2", which print_set misses; only a code the sub-sets use, not "CLOUD #564"
    code = re.search(r"\b([A-Z][A-Z0-9]{2,4})\s*#", who)
    named = code and any(c["set"].upper() == code.group(1) for sub in load() for c in sub["cards"])
    use = code.group(1) if code and named else print_set(w)
    return (use.upper(), m.group(1).lower())


def printing(db: DB, w: dict | None) -> dict:
    """The badges beside the art of one want, in rows. It never asks Scryfall while a page opens."""
    if not w:
        return {"finish": "", "printing_rows": []}
    details: dict = {}
    number = ""
    if ref := printings.own(w):
        code, n = ref
        number = f"{code.upper()} #{n.upper() if n[:1].isalpha() else n}"  # "J2", but "551a"
        details = printing_data.details(w, load()) or printings.others(db, w, ask=False).get(
            "details", {}
        )
    finish = groups.finish(w, details.get("finish", ""))
    frame = details.get("frame") or ""
    if not frame and re.search(r"\bborderless\b", (w.get("who") or "").partition("#")[2], re.I):
        frame = "Borderless"
    franchise = of(w)
    language = (w.get("lang") or "").capitalize() or details.get("language")
    lines = [
        [finish, frame, details.get("rarity")],
        [franchise if franchise != OTHER else "", number, language],
    ]
    return {
        "finish": finish,
        "printing_rows": [[x for x in line if x] for line in lines if any(line)],
    }


def loose(db: DB, *, include_returned: bool = False) -> dict[tuple[str, str], str]:
    """(print set, number) -> the mark of my copy furthest along, for copies in Grading that are
    linked to no want: a card held but not wanted still counts in its sub-set."""
    order = (grading.TO_SUBMIT, grading.IN_GRADING, grading.GRADED)
    best: dict[tuple[str, str], str] = {}
    for r in db.all(
        "SELECT game, set_name, number, name, state FROM grading_cards WHERE owner = ? AND "
        "(want_id IS NULL OR want_id NOT IN (SELECT id FROM wants))",
        grading.ME,
    ):
        code = grading.PRINT_SETS.get(str(r["set_name"] or "").lower(), "").upper()
        k = (code, str(r["number"] or "").lstrip("0").lower())
        if not code:  # added from a want since removed: its series is in game
            k = key({"set": r["game"], "who": r["name"]}) or k
        state = r["state"]
        if include_returned and state == grading.RETURNED:
            state = grading.TO_SUBMIT
        if k[0] and state in order:
            if order.index(state) >= order.index(best.get(k, grading.TO_SUBMIT)):
                best[k] = state
    return {k: WORDS[grading.STATE_WORDS[v]] for k, v in best.items()}


def _by_key(wants: list[dict]) -> dict[tuple[str, str], list[dict]]:
    by_key: dict[tuple[str, str], list[dict]] = {}
    for w in wants:
        if k := key(w):
            by_key.setdefault(k, []).append(w)
    return by_key


def _cards(sub: dict, by_key: Mapping, copies: Mapping) -> list[tuple[dict, list[dict], str]]:
    """Each card of a sub-set with the wants that name it and the word of a copy linked to none."""
    ks = [(c["set"].upper(), c["n"].lower()) for c in sub["cards"]]
    return [(c, by_key.get(k, []), copies.get(k, "")) for c, k in zip(sub["cards"], ks)]


def _held(cards: list, held: Mapping[int, str], owned: Mapping[int, dict]) -> int:
    """How many of those cards I hold, a card once: the N of "N of M held"."""
    return sum(bool(word) or any(mark(w["_id"], held, owned) for w in ws) for _, ws, word in cards)


def progress(
    wants: list[dict],
    held: Mapping[int, str],
    owned: Mapping[int, dict],
    copies: Mapping[tuple[str, str], str],
) -> list[tuple[str, int, int]]:
    """(title, cards held, cards) of every sub-set, counted as ``view`` counts "N of M held"."""
    by_key = _by_key(wants)
    subs = [(sub["title"], _cards(sub, by_key, copies)) for sub in load()]
    return [(title, _held(cards, held, owned), len(cards)) for title, cards in subs]


def view(  # pylint: disable=too-many-arguments,too-many-locals
    wants: list[dict],
    held: dict[int, str],
    owned: Mapping[int, dict],
    tile,
    ask: Mapping[str, str],
    copies: Mapping[tuple[str, str], str],
    refs_dir: Path,
    *,
    small: bool = False,
) -> list[tuple[str, list[tuple[str, list[dict]]]]]:
    """The Wants page's Cards view: (franchise, [(sub-set title, tiles)]) in the order the wants
    come. A sub-set shows whole once one of its cards is wanted or held; ``ask`` (the page's
    query) with "only" keeps only those cards, with "marks=off" leaves the marks out. A want in
    no sub-set shown goes under its print set, after the sub-sets.

    ``wants`` is every want to show, owned ones included; ``held`` for each want the word of its copy
    furthest along, ``owned`` the ids in Owned; ``tile(w)`` the tile of a want. A tile's caption is
    its mark: Have raw, In grading or Have slab. Faded (closed) are the cards not to look for: one
    held as a slab, while the marks show, and one that is no want with no copy in ``copies`` (from
    ``loose``)."""
    full, marks = not ask.get("only"), ask.get("marks") != "off"
    # a set picked: copies mark the cards of a sub-set its wants open, and open none themselves
    opens = not ask.get("set")

    def want_tile(w: dict, also: str = "") -> dict:
        word = furthest(mark(w["_id"], held, owned), also)
        t = tile(w)
        # a slab is done with, so it is faded like a paused want; a raw or graded-away copy is not
        done = word == SLAB if marks else False
        return t | {"caption": word if marks else "", "closed": done or t["closed"] and not word}

    by_key = _by_key(wants)
    shown, out = set(), {}  # type: ignore[var-annotated]
    for sub in load():
        cards = _cards(sub, by_key, copies)
        if not any(ws or (word and opens) for _, ws, word in cards):
            continue
        tiles, held_n = [], _held(cards, held, owned)
        for c, ws, word in cards:
            for w in ws:  # a foil and a plain want for one card: both shown
                shown.add(w["_id"])
                t = want_tile(w, word)
                tiles.append(t | {"pic": t["pic"] or c.get("img", "")})  # no art kept: Scryfall's
            if not ws and word:
                tiles.append(
                    missing(c)
                    | {"closed": marks and word == SLAB, "caption": word if marks else ""}
                )
            elif not ws and full:
                tiles.append(missing(c))
        # Only the checklist fallback is remote. Keep the picture selected for each want.
        for t in tiles:
            if t["pic"].startswith(ART):
                name = art_name(t["pic"])
                if (refs_dir / name).is_file():
                    t["pic"] = f"/small/{name}" if small else f"/refs/{name}"
        if ask.get("sort") == "name":
            tiles.sort(key=lambda t: t["name"].lower())
        title = f"{sub['title']} · {held_n} of {len(cards)} held"
        out.setdefault(sub["franchise"], []).append((title, tiles))
    rest = {}  # type: ignore[var-annotated]
    for w in wants:
        if w["_id"] not in shown:
            t = want_tile(w)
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
                [
                    t
                    | {
                        "caption": pills(t["caption"]),
                        "q": t["q"] + " " + title.partition(" · ")[0],
                    }
                    for t in ts
                    if not only or t["id"] in by_id
                ],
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
    """Fill each card's name, picture and details from Scryfall and write checklists.json."""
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
            if card:
                c = c | {"details": printings.details(card)}
            filled.append({**c, "name": card.get("name", c.get("name", "")), "img": img})
            time.sleep(0.1)  # Scryfall asks for no more than ten requests a second
        sub["cards"] = filled
        print(sub["title"], len(filled))
    FILE.write_text(json.dumps(subs, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build the checklist or save its pictures.")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--cache", action="store_true", help="save bundled pictures in refs/")
    action.add_argument("definitions", nargs="?", type=Path, help="JSON file of sub-sets")
    args = parser.parse_args()
    if args.cache:
        cache_art(config.Settings().refs_dir)
    else:
        build(args.definitions)
