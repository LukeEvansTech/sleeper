"""Cards away being graded: what was sent, in which submission, and what came back.

Cards arrive as PSA's own description lines, one per card ("2025 Magic the Gathering Final Fantasy
0545 Sky Captain, Army of One Character Borderless-Surge Foil"). A line is always kept as written,
read or not, and the same line twice is two copies. A graded card of Luke's (owner "me") moves to
Owned only when he presses Move to Owned; anyone else's card never does.

Every write that changes a stored row carries the version its form showed and checks it in the
write itself, so a second tab or a second press is refused rather than applied twice.
"""

from __future__ import annotations

import logging
import math
import re
import sqlite3
import time
from pathlib import Path

from . import match, photos, printings
from .db import DB

ME = "me"
GRADER = "PSA"
# PSA's order stages, in order, then the card back home.
STATUSES = (
    "Preparing",
    "Sent",
    "Arrived",
    "Order prep",
    "Research & ID",
    "Grading",
    "Assembly",
    "QA checks",
    "Shipped back",
    "Returned",
)
IN_GRADING, GRADED, MOVED, RETURNED = "in grading", "graded", "moved", "returned"
TO_SUBMIT = "to submit"  # a copy Luke has and means to send; in grading once in a submission
STATE_WORDS = {
    TO_SUBMIT: "To submit",
    IN_GRADING: "In grading",
    GRADED: "Graded",
    MOVED: "Moved to Owned",
    RETURNED: "Returned ungraded",
}
# The page's filters: which states each choice shows.
STATE_FILTER = {
    "submit": (TO_SUBMIT,),
    "grading": (IN_GRADING,),
    "graded": (GRADED,),
    "done": (MOVED, RETURNED),
}

GAMES = ("Magic the Gathering", "Pokemon", "One Piece")
# Trailing treatment words on PSA's lines; the longest that fits wins.
VARIANTS = (
    "Character Borderless-Surge Foil",
    "Woodblock Borderless-Foil",
    "Classic Comic Borderless-Foil",
    "Field Notes Borderless-Foil",
    "Borderless-Surge Foil",
    "Borderless-Foil",
    "Surge Foil",
    "Foil",
)
# PSA's game and set name to the set tag wants use, only where it is certainly that set.
SET_CODES = {
    ("magic the gathering", "final fantasy"): "FIN",
    ("magic the gathering", "avatar: the last airbender"): "TLA",
}
EMPTY = {"year": "", "game": "", "set_name": "", "number": "", "name": "", "variant": ""}
# PSA's Magic set name to the set code its printings are found by, for a card's own picture.
# An English Pokemon card needs no table: PSA writes its set code first ("Mep EN-...").
PRINT_SETS = {
    "final fantasy": "fin",
    "final fantasy commander": "fic",
    "final fantasy through the ages": "fca",
    "marvel's spider-man": "spm",
    "avatar: the last airbender": "tla",
}
log = logging.getLogger(__name__)


class Refused(ValueError):
    """A write refused, with the sentence the page shows."""


def parse_line(text: str) -> dict:
    """PSA's description of one card in parts; every part empty when the line cannot be read."""
    m = re.match(r"\s*(\d{4})\s+(.+?)\s*$", text)
    if not m:
        return dict(EMPTY)
    year, rest = m.groups()
    game = next((g for g in GAMES if rest.lower().startswith(g.lower() + " ")), "")
    after = rest[len(game) :].strip()
    num = re.search(r"(?:^|\s)(\d{3,4})(?=\s|$)", after)
    if not num:
        return dict(EMPTY)
    before, tail = after[: num.start()].strip(), after[num.end() :].strip()
    if not tail:
        return dict(EMPTY)
    variant = next(
        (
            v
            for v in sorted(VARIANTS, key=len, reverse=True)
            if tail.lower().endswith(" " + v.lower())
        ),
        "",
    )
    name = tail[: len(tail) - len(variant)].strip() if variant else tail
    return {
        "year": year,
        # an unknown game keeps everything before the number, with no set of its own
        "game": game or before,
        "set_name": before if game else "",
        "number": num.group(1),
        "name": name,
        "variant": variant,
    }


def numbers_of(w: dict) -> set[int]:
    """Card numbers a want names: its card list, "#545" in its name, and 3-4 digits in its search."""
    found = {n for n in match.card_numbers(str(w.get("cards") or "")) if n.isdigit()}
    found |= set(re.findall(r"#(\d{1,4})\b", str(w.get("who") or "")))
    found |= set(re.findall(r"(?<![\w-])(\d{3,4})(?![\w-])", str(w.get("q") or "")))
    return {int(n) for n in found}


def want_for(db: DB, card: dict) -> int | None:
    """The one want of the card's set carrying its number; none when no want, or several, do."""
    code = SET_CODES.get((card["game"].lower(), card["set_name"].lower()))
    if not code or not card["number"]:
        return None
    hits = [
        w["_id"]
        for w in db.wants()
        if w.get("set") == code and int(card["number"]) in numbers_of(w)
    ]
    return hits[0] if len(hits) == 1 else None


def pokemon(card) -> bool:
    return str(card["game"]).lower() == "pokemon"


def printing(card) -> tuple[str, str] | None:
    """(set code, collector number) of a card's printing, or None when not one we can find: a Magic
    card of a set we know, or an English Pokemon card, whose set PSA writes code first."""
    number = str(card["number"] or "")
    if pokemon(card):
        m = re.match(r"(\w{2,4}) EN-", str(card["set_name"]))
        code = m.group(1).upper() if m else ""
    elif str(card["game"]).lower() == "magic the gathering":
        code = PRINT_SETS.get(str(card["set_name"]).lower(), "")
    else:
        code = ""
    return (code, str(int(number))) if code and number.isdigit() else None


def picture(card, refs_dir: Path) -> str:
    """The card's own picture in refs_dir, from its printing, or "": never fetched here."""
    found = printing(card)
    named = photos.pokemon_file if pokemon(card) else photos.printing_file
    name = named(*found) if found else ""
    return name if name and (refs_dir / name).is_file() else ""


def fetch_pictures(
    db: DB, refs_dir: Path, ids: list[int] | None = None, pause: float | None = None
) -> list[tuple[dict, str]]:
    """Fetch the picture of each card (those in ids, else all) that has none yet:
    (card, file name or "" when its printing was not found). Cards with no printing to look up
    come back with "" too, without a call; one failed call is that card's "", not the end. A Magic
    card keeps to Scryfall's pace and its hour's rest after a refusal, as in printings.py."""
    out = []
    for row in db.all("SELECT * FROM grading_cards ORDER BY id"):
        card = dict(row)
        if (ids is not None and card["id"] not in ids) or picture(card, refs_dir):
            continue
        found = printing(card)
        got = ""
        magic = not pokemon(card)
        if found and not (magic and db.get(printings.REFUSED, 0) > time.time() - 3600):
            try:
                fetch = photos.fetch_printing if magic else photos.fetch_pokemon
                got = fetch(*found, card["name"], refs_dir)
            except Exception as e:  # pylint: disable=broad-exception-caught
                log.warning("picture of grading card %s not fetched: %s", card["id"], e)
                if magic and getattr(e, "code", 0) in (403, 429):
                    db.put(printings.REFUSED, time.time())
            gap = printings.PAUSE if magic else 0.1  # each service asks for one between calls
            time.sleep(gap if pause is None else pause)
        out.append((card, got))
    return out


def add_cards(db: DB, text: str, owner: str, submission_id: int | None) -> tuple[list[int], int]:
    """Store one card per non-blank line; (their ids, how many lines could not be read)."""
    added, unread = [], 0
    for line in (x.strip() for x in text.splitlines()):
        if not line:
            continue
        card = parse_line(line)
        unread += not card["name"]
        card_id = db.run(
            "INSERT INTO grading_cards (submission_id, owner, line, year, game, set_name, number, "
            "name, variant, want_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            submission_id,
            owner,
            line[:300],
            *card.values(),
            want_for(db, card) if card["name"] else None,
        )
        added.append(card_id)
    return added, unread


def to_submit(db: DB, want: dict) -> int:
    """Add a copy Luke has of the card a want names, to send for grading; the new card's id."""
    with db.tx() as c:
        return insert_submission_card(c, want)


def insert_submission_card(c: sqlite3.Connection, want: dict) -> int:
    """Add a raw copy in the same transaction as its new catalogue record."""
    cur = c.execute(
        "INSERT INTO grading_cards (owner, line, game, name, want_id, state) VALUES (?, ?, ?, ?, ?, ?)",
        (
            ME,
            str(want["who"])[:300],
            str(want.get("set") or ""),
            str(want["who"])[:300],
            want["_id"],
            TO_SUBMIT,
        ),
    )
    return int(cur.lastrowid or 0)


def money(raw: str, label: str) -> float | None:
    """An optional amount from a form: empty is none, anything else a finite number of zero or more."""
    raw = raw.strip().lstrip("$£").replace(",", "")
    if not raw:
        return None
    try:
        v = float(raw)
    except ValueError as e:
        raise Refused(f"{label} must be a number.") from e
    if not math.isfinite(v) or v < 0:
        raise Refused(f"{label} must be a number of zero or more.")
    return v


def owner_of(raw: str) -> str:
    return raw.strip()[:40] or ME


def save_submission(db: DB, form: dict, sub_id: int | None, version: int | None) -> int:
    """Add a submission, or change one whose version still matches the form's."""
    status = str(form.get("status") or STATUSES[0])
    if status not in STATUSES:
        raise Refused("Choose a status from the list.")
    sent = str(form.get("sent_on") or "").strip()
    if sent and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", sent):
        raise Refused("Sent must be a date.")
    vals = (
        str(form.get("grader") or "").strip()[:20] or GRADER,
        str(form.get("ref") or "").strip()[:40],
        str(form.get("service") or "").strip()[:40],
        sent,
        status,
        str(form.get("notes") or "").strip()[:2000],
        money(str(form.get("cost") or ""), "Cost"),
    )
    cols = "grader, ref, service, sent_on, status, notes, cost"
    if sub_id is None:
        return db.run(f"INSERT INTO submissions ({cols}) VALUES (?, ?, ?, ?, ?, ?, ?)", *vals)
    with db.tx() as c:
        cur = c.execute(
            "UPDATE submissions SET grader = ?, ref = ?, service = ?, sent_on = ?, status = ?, "
            "notes = ?, cost = ?, version = version + 1, updated = datetime('now') "
            "WHERE id = ? AND version = ?",
            (*vals, sub_id, version),
        )
        if cur.rowcount != 1:
            raise Refused(STALE)
    return sub_id


STALE = "This changed since the page was loaded, so nothing was saved. Look again and retry."


def save_card(db: DB, card_id: int, version: int, form: dict) -> None:
    """Change one card; its state follows its grade unless it has moved to Owned. A card to
    submit stays so until it is put in a submission."""
    sub = str(form.get("submission_id") or "")
    want = str(form.get("want_id") or "")
    sub_id = int(sub) if sub.isdigit() else None
    want_id = int(want) if want.isdigit() else None
    if sub_id is not None and not db.one("SELECT 1 FROM submissions WHERE id = ?", sub_id):
        raise Refused("That submission no longer exists.")
    if want_id is not None and not db.want(want_id):
        raise Refused("That want no longer exists.")
    grade = str(form.get("grade") or "").strip()[:20]
    state = RETURNED if form.get("returned") else GRADED if grade else IN_GRADING
    with db.tx() as c:
        cur = c.execute(
            "UPDATE grading_cards SET owner = ?, submission_id = ?, declared = ?, grade = ?, "
            "cert = ?, want_id = ?, "
            "state = CASE WHEN state = ? OR (state = ? AND ?) THEN state ELSE ? END, "
            "version = version + 1, updated = datetime('now') WHERE id = ? AND version = ?",
            (
                owner_of(str(form.get("owner") or "")),
                sub_id,
                money(str(form.get("declared") or ""), "Declared value"),
                grade,
                str(form.get("cert") or "").strip()[:20],
                want_id,
                MOVED,
                TO_SUBMIT,
                state == IN_GRADING and sub_id is None,
                state,
                card_id,
                version,
            ),
        )
        if cur.rowcount != 1:
            raise Refused(STALE)


def delete_card(db: DB, card_id: int, version: int) -> None:
    with db.tx() as c:
        if (
            c.execute(
                "DELETE FROM grading_cards WHERE id = ? AND version = ?", (card_id, version)
            ).rowcount
            != 1
        ):
            raise Refused(STALE)


def owned_grade(grade: str, grader: str) -> str:
    """The grade as Owned writes it: "10" from PSA is "PSA 10"; words given in full stay as typed."""
    return f"{grader} {grade}" if re.match(r"[\d.]", grade) else grade


def move_to_owned(db: DB, card_id: int, version: int) -> int:
    """Put a graded card of Luke's on Owned through its want, and return the number of that want.
    A second copy at the same grade counts up Owned's "x2"; another grade is refused, as Owned keeps
    one grade per want."""
    with db.tx() as c:
        c.execute("BEGIN IMMEDIATE")  # read the current grade after any pending claim
        row = c.execute(
            "SELECT g.*, coalesce(s.grader, ?) AS grader FROM grading_cards g "
            "LEFT JOIN submissions s ON s.id = g.submission_id WHERE g.id = ?",
            (GRADER, card_id),
        ).fetchone()
        if not row or row["version"] != version or row["state"] == MOVED:
            raise Refused(STALE)
        if row["owner"] != ME:
            raise Refused("Only your own cards move to Owned.")
        if row["state"] != GRADED or not row["grade"]:
            raise Refused("Record the grade before moving the card to Owned.")
        if (
            row["want_id"] is None
            or not c.execute("SELECT 1 FROM wants WHERE id = ?", (row["want_id"],)).fetchone()
        ):
            raise Refused("Link the card to a want first: Owned lists wants.")
        grade = owned_grade(row["grade"], row["grader"])
        had = c.execute("SELECT grade FROM owned WHERE want_id = ?", (row["want_id"],)).fetchone()
        if had:
            base = re.sub(r"\s*x\d+$", "", had["grade"].strip())
            if base != grade:
                raise Refused(
                    f"That want is already owned at {had['grade']}; Owned keeps one grade."
                )
            n = re.search(r"\bx(\d+)$", had["grade"].strip())
            grade = f"{base} x{(int(n.group(1)) if n else 1) + 1}"
        # the version check is in the write: a second press finds the version moved on
        if (
            c.execute(
                "UPDATE grading_cards SET state = ?, version = version + 1, updated = datetime('now') "
                "WHERE id = ? AND version = ?",
                (MOVED, card_id, version),
            ).rowcount
            != 1
        ):
            raise Refused(STALE)
        DB.own(c, row["want_id"], grade)
        return int(row["want_id"])


def cards(db: DB, owner: str = "", state: str = "") -> list[sqlite3.Row]:
    sql, args = "SELECT * FROM grading_cards WHERE 1 = 1", []
    if owner == "mine":
        sql += " AND owner = ?"
        args.append(ME)
    elif owner == "others":
        sql += " AND owner != ?"
        args.append(ME)
    if state in STATE_FILTER:
        sql += f" AND state IN ({', '.join('?' * len(STATE_FILTER[state]))})"
        args += STATE_FILTER[state]
    return db.all(sql + " ORDER BY id", *args)


def submissions(db: DB) -> list[sqlite3.Row]:
    return db.all("SELECT * FROM submissions ORDER BY coalesce(nullif(sent_on, ''), created) DESC")


def label(sub) -> str:
    return " ".join(x for x in (sub["grader"], sub["ref"] or f"#{sub['id']}") if x)
