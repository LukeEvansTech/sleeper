"""The words each list's search looks through. The rule itself is fieldkit's (``fieldkit.find``),
the same on the page, the server and the phone."""

from __future__ import annotations

from fieldkit.find import fold, matches

from . import match
from .grading import STATE_WORDS

__all__ = ["fold", "grading", "listing", "matches", "want"]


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
