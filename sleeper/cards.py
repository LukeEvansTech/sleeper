"""The Cards view every list page can switch to: pictures only, a heading per franchise."""

from __future__ import annotations

import re
from collections.abc import Iterable

from fieldkit import pages

from . import find

# A franchise, the set tags wants use for it, and words naming it in a grader's description.
FRANCHISES = (
    ("Final Fantasy", ("FIN", "FIC", "FCA"), ("final fantasy",)),
    ("Avatar: The Last Airbender", ("TLA", "TLE"), ("avatar",)),
    ("The Lord of the Rings", ("LTR", "LTC", "HOB", "HOC"), ("lord of the rings", "hobbit")),
    ("Spider-Man", ("SPM",), ("spider-man",)),
    ("Pokémon", ("PKM",), ("pokemon", "pokémon")),
    ("Dragon Ball Super", ("DBS",), ("dragon ball",)),
    ("Evangelion", ("EVA",), ("evangelion",)),
    ("Fullmetal Alchemist", ("FMA",), ("fullmetal alchemist",)),
    ("Chainsaw Man", ("CSM",), ("chainsaw man",)),
    ("Attack on Titan", ("AOT",), ("attack on titan",)),
)
OTHER = "Other"
# Magic set tags: their listings say which finish the copy is.
MTG_SETS = {"FIN", "FIC", "FCA", "TLA", "TLE", "LTR", "LTC", "HOB", "HOC", "SPM", "SLD"}
VIEW_LABELS = {
    "list": "Table",
    "cards": "Cards",
}  # the view switch's words, on the page and the phone


def franchise(tag: str, text: str = "") -> str:
    """The franchise of a set tag ("FIN"), else of words in text ("Magic Final Fantasy"), else Other."""
    tag, text = (tag or "").strip().upper(), (text or "").lower()
    for name, tags, _ in FRANCHISES:
        if tag in tags:
            return name
    return next((name for name, _, words in FRANCHISES if any(w in text for w in words)), OTHER)


def finish(r: dict) -> str:
    """A Magic listing's finish as its title states it; "" for other games.

    PSA labels a foil "FOIL" ("BORDERLESS-FOIL"), so a slab title copied from its label without
    the word is most likely non-foil, but a seller may simply leave it out: that reads as not stated.
    """
    if str(r["want"].get("set") or "").upper() not in MTG_SETS:
        return ""
    t = str(r.get("title") or "").lower()
    if re.search(r"non[- ]?foil|\bregular\b", t):
        return "Non-foil"
    if "surge" in t:
        return "Surge foil"
    return "Foil" if "foil" in t else "Foil not stated"


def order(items: Iterable[dict]) -> list[str]:
    """The franchises of items with a "franchise" key, in the order the Cards view heads them."""
    return [name for name, _ in grouped(items)]


def grouped(tiles: Iterable[dict]) -> list[tuple[str, list[dict]]]:
    """Tiles for fieldkit's picture_grid under their franchise, Other last, tile order kept.

    A tile is {"id", "href", "name", "pic", "closed", "franchise", "q"}: q is its filter text."""
    return pages.grouped(tiles, lambda t: t["franchise"], [OTHER])


def listing_tiles(rows: Iterable[dict], img) -> list[dict]:
    """Tiles for listings (Deals, Ended): each opens its deal page."""
    return [
        {
            "id": f"deal-{r['item_id']}-{r['kind']}",
            "href": f"/deal/{r['item_id']}/{r['kind']}",
            "name": r["want"].get("who", ""),
            # a stored address that is not http(s) is never drawn through the picture macro
            "pic": (
                img(r["img"], 500)
                if str(r.get("img") or "").startswith(("https://", "http://"))
                else ""
            ),
            "closed": False,
            "franchise": franchise(r["want"].get("set", "")),
            "caption": finish(r),
            "q": find.listing(r),
        }
        for r in rows
    ]
