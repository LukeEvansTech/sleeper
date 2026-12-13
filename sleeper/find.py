"""The filter box on the list pages and ?q= on the API: one matching rule, so the page, the server
and the phone agree on what a query matches.

The rule: fold the query and the row's text (Unicode NFKD, combining marks dropped, lower case),
split the query on whitespace, and keep the row when every word is a substring of its text. A blank
query keeps every row. The page's script (templates/_find.html) applies the same rule as you type.
"""

from __future__ import annotations

import unicodedata

from . import match
from .grading import STATE_WORDS


def fold(text: str) -> str:
    """ "Pokémon" -> "pokemon": what both sides of a match are compared as."""
    return "".join(
        c
        for c in unicodedata.normalize("NFKD", text)
        if not unicodedata.category(c).startswith("M")
    ).lower()


def matches(q: str | None, text: str) -> bool:
    """Every word of q appears somewhere in text, ignoring case and accents."""
    hay = fold(text)
    return all(w in hay for w in fold(q or "").split())


def _join(*parts) -> str:
    return " ".join(str(p) for p in parts if p)


def listing(r: dict) -> str:
    """A listing on Deals or Ended: its card, set, print code, eBay title and grade."""
    w = r.get("want") or {}
    grade = match.label(r.get("kind") or "", r.get("star") or "-")
    return _join(w.get("who"), w.get("set"), w.get("cards"), r.get("title"), grade)


def want(w: dict, grade: str = "") -> str:
    """A want on Wants, or an owned card with its grade on Owned."""
    return _join(w.get("who") or w.get("q"), w.get("set"), w.get("cards"), grade)


def grading(c: dict, sub: dict | None) -> str:
    """A card in grading: as read and as written, its grade and state, and its submission."""
    s = sub or {}
    return _join(
        c.get("name"),
        c.get("line"),
        c.get("game"),
        c.get("set_name"),
        c.get("number"),
        c.get("variant"),
        c.get("grade"),
        c.get("owner"),
        STATE_WORDS.get(c.get("state", ""), ""),
        s.get("grader"),
        s.get("ref"),
        s.get("service"),
        s.get("status"),
    )
