"""Read a graded listing's slab label from its photo, so a CGC (or other) slab sold as PSA 10 is dropped.

Titles lie: a CGC 9 was listed as "PSA 10" (2026-11-06), and a Japanese Lust titled with no
language at all was rated as the English print (2026-11-13; its label read "BT/FMA JP"). The photo
check compares art only, so a vision model (the cluster's LiteLLM, OpenAI-compatible) reads the
label instead.
"""

from __future__ import annotations

import logging
from pathlib import Path

from fieldkit import images, llm_cache
from fieldkit.db import DB
from fieldkit.llm import LLM

from . import match

log = logging.getLogger(__name__)

GRADERS = {"PSA", "CGC", "BGS", "SGC", "TAG", "ACE", "ARS", "OTHER", "NONE"}
# Only these count: asked for "any other language", the model called English MTG labels OTHER
# (17 Final Fantasy slabs dropped on 2026-11-13). A label naming none of them is inconclusive.
LANGS = {"JAPANESE", "CHINESE", "KOREAN", "INDONESIAN"}
NO_SLAB = "no slab in the photo"
NOT_FOIL = "slab does not say foil"
SAYS = "slab says "  # and a language
PROMPT_V = 2  # 2: sure may be true for NONE when the photo shows a bare card

PROMPT = """This is a photo from an eBay listing of a graded trading card. Read the grading label on
the slab (the plastic case) and answer in JSON only:

{"grader": "PSA" | "CGC" | "BGS" | "SGC" | "TAG" | "ACE" | "ARS" | "OTHER" | "NONE",
 "grade": "the numeric grade on the label, e.g. 10 or 9.5, or empty",
 "lang": "JAPANESE" | "CHINESE" | "KOREAN" | "INDONESIAN" | "",
 "foil": true | false | null,
 "sure": true | false}

PSA labels have a red border and the PSA logo; CGC labels say CGC / CERTIFIED GUARANTY COMPANY;
BGS / Beckett labels are silver or gold with subgrades. NONE: no slab or no label in the photo.
lang is the card's language as the label names it: JP or JAPANESE is JAPANESE; CHINESE, S-CHINESE,
SIMPLIFIED CHINESE, T-CHINESE or CN is CHINESE; KOREAN or KR is KOREAN.
Use INDONESIAN for an Indonesian label and "" for anything else, including an unstated language.
foil is read off the label's description of the card: true when it has the word FOIL (FOIL, RAINBOW
FOIL, SURGE FOIL), false when the description is clearly legible and has no such word, null when
it cannot be read.
sure is true only when the label's company is clearly legible, or, for NONE, when the photo
clearly shows a bare card with no slab around it."""


CARD_PROMPT = """This is a photo from an eBay listing of a raw (ungraded) trading card. In which
language is the card printed? Read the card's own text (name, rules text), not the listing.
Union Arena cards: a code starting UA (e.g. UA37BT/FMA-1-077) is the Japanese print, one
starting UE09BT, UE15BT or another English set code is the English print.
Answer in JSON only:

{"lang": "ENGLISH" | "JAPANESE" | "CHINESE" | "KOREAN" | "INDONESIAN" | "OTHER" | "NONE", "sure": true | false}

NONE: no card text can be read in the photo. sure is true only when the printed text is clearly
legible."""
CARD_LANGS = {"ENGLISH", "JAPANESE", "CHINESE", "KOREAN", "INDONESIAN", "OTHER", "NONE"}


def _ask(llm: LLM, db: DB, photo: Path, prompt: str, ok) -> dict | None:
    """The model's JSON answer about the photo (stored per photo and prompt), or None when the
    photo is no image, the call failed, or the answer lacks what the caller needs."""
    try:
        jpeg = images.as_jpeg(photo.read_bytes(), quality=90)
    except OSError:  # a missing or unreadable file
        jpeg = None
    if jpeg is None:
        photo.unlink(missing_ok=True)  # so the next sweep downloads it again
        return None
    return llm_cache.ask(db, llm, prompt, [jpeg], max_tokens=200, ok=ok)


def read(llm: LLM, db: DB, photo: Path) -> dict | None:
    """{'grader', 'grade', 'sure'} from the photo, or None when the model gave no usable answer."""
    return parse(_ask(llm, db, photo, PROMPT, lambda v: _grader(v) in GRADERS))


def read_card_lang(llm: LLM, db: DB, photo: Path) -> dict | None:
    """{'card_lang', 'sure'} for a raw card's printed language, or None with no usable answer."""
    v = _ask(llm, db, photo, CARD_PROMPT, lambda v: _lang(v) in CARD_LANGS)
    return {"card_lang": _lang(v), "sure": v.get("sure") is True} if v else None


def card_wrong(v: dict | None, lang: str | None = None) -> str:
    """Why a raw card's printed language rules it out for a want in lang (None: English), or ''."""
    if not v or not v.get("sure") or v.get("card_lang") in (None, "NONE", "OTHER"):
        return ""
    if v["card_lang"].lower() != (lang or "english"):
        return f"card is {v['card_lang'].title()}"
    return ""


def _grader(v: dict) -> str:
    return str(v.get("grader", "")).upper()


def _lang(v: dict) -> str:
    return str(v.get("lang") or "").strip().upper()


def parse(v: dict | None) -> dict | None:
    """The slab read in a model's JSON answer, or None when it names no known grader."""
    if not v or _grader(v) not in GRADERS:
        return None
    return {
        "grader": _grader(v),
        "grade": str(v.get("grade") or "").strip(),
        "lang": _lang(v) if _lang(v) in LANGS else "",
        "foil": v.get("foil") if isinstance(v.get("foil"), bool) else None,
        "sure": v.get("sure") is True,
    }


def grade_of(v: dict) -> float | None:
    """The label's grade as a number from 1 to 10, or None when none was read."""
    try:
        grade = float(v.get("grade") or "")
    except ValueError:
        return None
    return grade if 1 <= grade <= 10 else None


def stale(v: dict, want: dict | None = None) -> bool:
    """Was this read stored before labels were checked for what the want asks (language, foil)?"""
    asked = "lang" not in v or (bool((want or {}).get("foil")) and "foil" not in v)
    return "failed" not in v and asked  # a failed read is retried on its own terms


def unsure(v: dict, want: dict | None = None) -> bool:
    """Is a read worth repeating on a new photo: unsure, no slab, no grade, or, for a foil want,
    a finish that could not be read?"""
    no_finish = bool((want or {}).get("foil")) and v.get("foil") is None
    return not v.get("sure") or v.get("grader") == "NONE" or not grade_of(v) or no_finish


def for_another(why: str) -> bool:
    """Is a ``wrong`` answer about this want alone (the card's language, its finish)? A want for that
    one may take the slab; another grader's or a lower grade is right for none."""
    return why == NOT_FOIL or why.startswith(SAYS)


def wrong(v: dict | None, want: dict | str | None = None, star: str = "-") -> str:
    """Why a slab read rules out a PSA listing of a want, or ''. The want may be given as its
    language alone (None: English); a want with ``foil`` set takes only a label that says foil.
    ``star`` is the listing's bucket: one titled a lower grade ("g9") needs only that grade."""
    ask = want if isinstance(want, dict) else {"lang": want}
    lang = ask.get("lang")
    if not v or not v["sure"]:
        return ""
    if v["grader"] == "NONE":
        return NO_SLAB  # a raw card titled "PSA 10" (seen 2026-11-17)
    if v["grader"] != "PSA":
        return f"slab is {v['grader']} {v['grade']}".strip()
    said = (v.get("lang") or "").upper()
    # Cached reads skip parse(): one stored by the pre-2026-11-13 prompt can still say OTHER.
    if said in LANGS and said.lower() != (lang or "english"):
        return f"{SAYS}{said.title()}"
    grade = grade_of(v)
    if grade is not None and grade < float(match.grade_of(star)):
        return f"slab is PSA {v['grade']}"
    # Titles leave the finish out; the label does not (a null read is inconclusive).
    return NOT_FOIL if ask.get("foil") and v.get("foil") is False else ""


def bare(read: dict, want: dict | str | None) -> bool:
    """Has this listing been seen as a bare card, with no PSA slab read since?"""
    return bool(read.get("hold")) or ("failed" not in read and wrong(read, want) == NO_SLAB)
