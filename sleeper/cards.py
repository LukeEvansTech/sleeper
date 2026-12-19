"""The Cards view every list page can switch to: photos and linked captions, a heading per franchise."""

from __future__ import annotations

import re
from collections.abc import Iterable

from fieldkit import pages
from markupsafe import Markup

from . import find, pictures
from .export import MTG_NUMBER, print_set
from .match import card_numbers

# A franchise, the set tags wants use for it, and words naming it in a grader's description.
FRANCHISES = (
    ("Final Fantasy", ("FIN", "FIC", "FCA"), ("final fantasy",)),
    ("Avatar: The Last Airbender", ("TLA", "TLE"), ("avatar",)),
    ("The Lord of the Rings", ("LTR", "LTC", "HOB", "HOC"), ("lord of the rings", "hobbit")),
    ("Spider-Man", ("SPM",), ("spider-man",)),
    ("Dune", ("DUNE",), ("secret lair x dune",)),
    ("Hatsune Miku", ("MIKU",), ("hatsune miku",)),
    ("Pokémon", ("PKM",), ("pokemon", "pokémon")),
    ("Dragon Ball Super", ("DBS",), ("dragon ball",)),
    ("Evangelion", ("EVA",), ("evangelion",)),
    ("Fullmetal Alchemist", ("FMA",), ("fullmetal alchemist",)),
    ("Chainsaw Man", ("CSM",), ("chainsaw man",)),
    ("Attack on Titan", ("AOT",), ("attack on titan",)),
)
OTHER = "Other"
# Magic set tags: their listings say which finish the copy is.
MTG_SETS = {
    "FIN",
    "FIC",
    "FCA",
    "TLA",
    "TLE",
    "LTR",
    "LTC",
    "HOB",
    "HOC",
    "SPM",
    "SLD",
    "DUNE",
    "MIKU",
}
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


def of(w: dict) -> str:
    """The franchise of a want: its set tag, else its name ("... Secret Lair x Final Fantasy")."""
    return franchise(w.get("set", ""), w.get("who", ""))


def want_order(w: dict, by: str = "number") -> tuple:
    """Sort key for the wants of one set: those switched on first, then by card number or by name.

    By number, a mixed set (SLD) keeps each franchise together, Other last; then the print set
    (FIN, FIC, FCA), a named sub-set ("276/217 · Ascended Heroes") and the collector number."""
    who = str(w.get("who") or "")
    name = who.lower()
    if by == "name":
        return (not w.get("_enabled"), name)
    cards = str(w.get("cards") or "")
    # the number the name states ("FIN #0364", "276/217"), else the first one listed or named
    fraction = re.compile(r"(\d+)\s*/\s*\d")
    m = MTG_NUMBER.search(who) or fraction.search(who) or fraction.search(cards)
    listed = [] if m else sorted(card_numbers(cards) or card_numbers(who))
    m = m or re.search(r"(\d+)", cards) or re.search(r"-(\d+)", who)  # "58", "BT7-115"
    number = listed[0] if listed else m.group(1) if m else "~"
    number = number.zfill(6) if number.isdigit() else number  # "AP11" follows the numbers
    fr, code = of(w), print_set(w)
    code = (w.get("set") or "") if code.isdigit() else code  # "277/217" is no print code
    # a name's "· Ascended Heroes" is a sub-set only where no print code names one
    sub_set = who.partition(" · ")[2].lower() if code == (w.get("set") or "") else ""
    return (not w.get("_enabled"), fr == OTHER, fr, code, sub_set, number, name)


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


def pills(mark: str, note: str = "") -> Markup:
    """The line under a tile: the mark of my copy as a green pill, then a plain one for note.
    The markup is fieldkit's badge macro's."""
    drawn = Markup("").join(
        Markup('<span class="{}">{}</span>').format(cls, text)
        for cls, text in (("badge ok", mark), ("badge", note))
        if text
    )
    return Markup('<span class="row">{}</span>').format(drawn) if drawn else drawn


def listing_groups(lead: list[tuple[str, list[dict]]], rows: Iterable[dict], img) -> list:
    """Listing tiles by franchise, after any leading groups of listings (today's deals)."""
    return [(t, listing_tiles(g, img)) for t, g in lead] + grouped(listing_tiles(rows, img))


def listing_tiles(rows: Iterable[dict], img) -> list[dict]:
    """Tiles for listings (Deals, Ended): each opens its deal page."""
    return [
        {
            "id": f"deal-{r['item_id']}-{r['kind']}",
            "href": f"/deal/{r['item_id']}/{r['kind']}",
            "name": r["want"].get("who", ""),
            # a stored address that is not http(s) is never drawn through the picture macro
            "pic": (
                img(r, 500)
                if str(r.get("img") or "").startswith(("https://", "http://"))
                else r.get("card_art", "")
            ),
            "full": pictures.preview(r),
            "figure": r.get("figure", ""),
            "closed": False,
            "franchise": of(r["want"]),
            "caption": pills(r.get("mark", ""), finish(r)),
            "q": find.listing(r),
        }
        for r in rows
    ]
