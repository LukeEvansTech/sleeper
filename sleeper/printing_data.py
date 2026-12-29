"""Identify a Magic printing and its bundled details without loading the database or a client."""

from __future__ import annotations

import functools
import json
import re
from pathlib import Path

FILE = Path(__file__).with_name("checklists.json")
UA_TAGS = ("FMA", "EVA", "CSM", "AOT")
PRINT = re.compile(r"\b([A-Z][A-Z0-9]{2,3}) #([\w-]+)")  # "FIC #212", "PPRO #2025-3"


@functools.cache
def load() -> list[dict]:
    return json.loads(FILE.read_text(encoding="utf-8")) if FILE.exists() else []


def own(w: dict) -> tuple[str, str] | None:
    """(set code, collector number) of a Magic want named "Terra FIC #212", or "Cloud #0564" with
    its set kept apart, else None."""
    if w.get("set") in ("PKM", "DBS", *UA_TAGS):
        return None
    who = w.get("who") or ""
    m = PRINT.search(who) or re.search(r"()#([\w-]+)", who)
    code = m[1] or w.get("set") or "" if m else ""
    return (code.lower(), m[2].lstrip("0").lower()) if m and code else None


def face(name: str) -> str:
    """A card's first face as letters only: "Cloud, EX-Soldier" and "Cloud, Ex-SOLDIER" agree."""
    return re.sub(r"[^a-z]", "", re.split(r"\s*//?\s*", name, maxsplit=1)[0].lower())


def has_name(w: dict, names: list[str]) -> bool:
    """Is the want for a card of one of these names? "Kefka FIN #543" is Kefka, Court Mage."""
    name = face(re.split(r"\s(?:\w{3,4}\s+)?#", w["who"], maxsplit=1)[0])
    return bool(name) and any(n in name or name in n for n in names)


def details(w: dict, checklists: list[dict]) -> dict:
    """Only use a finish when the card name, print set and collector number agree."""
    ref = own(w)
    if ref:
        for sub in checklists:
            for card in sub["cards"]:
                if "details" in card and (card["set"].lower(), card["n"].lower()) == ref:
                    name = face(card["name"])
                    if name and has_name(w, [name]):
                        return card["details"]
    return {}
