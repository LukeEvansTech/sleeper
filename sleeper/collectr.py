"""Reconcile a Collectr USD export. Never infer a sale, change a grade or overwrite a purchase."""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import re
import sqlite3
from collections import Counter
from decimal import Decimal
from urllib.parse import urlencode

from fieldkit.db import fingerprint

from . import catalogue, pokemon_sources, printings
from .db import DB

MAX_BYTES = 2_000_000
MAX_ROWS = 1000
COLUMNS = {
    "Category",
    "Set",
    "Product Name",
    "Card Number",
    "Variance",
    "Grade",
    "Quantity",
    "Watchlist",
}
MTG = {
    "Universes Beyond: FINAL FANTASY": "FIN",
    "Commander: FINAL FANTASY": "FIC",
    "Final Fantasy: Through the Ages": "FCA",
    "Avatar: The Last Airbender": "TLA",
    "Avatar: The Last Airbender Eternal": "TLE",
    "Secret Lair Drop Series": "SLD",
    "The Lord of the Rings: Tales of Middle-earth": "LTR",
    "Commander: The Lord of the Rings: Tales of Middle-earth": "LTC",
}


def price(text: str) -> float:
    if not text:
        return 0
    if not re.fullmatch(r"(?:\d{1,9}|\d{1,3}(?:,\d{3}){1,2})(?:\.\d{1,6})?", text):
        raise ValueError("Invalid USD market price.")
    return float(Decimal(text.replace(",", "")))


def parse(raw: bytes) -> list[dict]:
    if len(raw) > MAX_BYTES or b"\x00" in raw:
        raise ValueError("Choose a UTF-8 Collectr CSV up to 2 MB.")
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    headers = reader.fieldnames or []
    market = [h for h in headers if re.fullmatch(r"Market Price \(As of \d{4}-\d{2}-\d{2}\)", h)]
    if not COLUMNS.issubset(headers) or len(market) != 1 or len(headers) != len(set(headers)):
        raise ValueError("Use the original Collectr CSV with a dated Market Price column.")
    day = dt.date.fromisoformat(market[0][-11:-1])
    if day > dt.datetime.now(dt.timezone.utc).date():
        raise ValueError("The price date is in the future.")
    rows = []
    for i, r in enumerate(reader, 2):
        if i > MAX_ROWS + 1:
            raise ValueError(f"Limit the file to {MAX_ROWS} rows.")
        if None in r or None in r.values():
            raise ValueError(f"Check the column count on row {i}.")
        row = {k: v.strip() for k, v in r.items() if k in COLUMNS}
        if max(map(len, row.values())) > 240:
            raise ValueError(f"A field on row {i} is too long.")
        row["usd"] = r[market[0]].strip()
        row["day"] = day.isoformat()
        rows.append(row)
    if not rows:
        raise ValueError("No cards found in this file.")
    return rows


def printing(r: dict) -> dict:
    """Use the original import's Pokémon names, including 1st Edition and foreign prints."""
    game, edition, name, no = (r[k] for k in ("Category", "Set", "Product Name", "Card Number"))
    if not all((name, edition, no)):
        raise ValueError("Missing name, set or number")
    if game == "Pokemon":
        first = " 1st Edition" if r["Variance"].startswith("1st Edition") else ""
        who = f"{name} {no}{first} · {edition}"
        lang = next(
            (v for k, v in [("(JP)", "ja"), ("(CN)", "zh-tw"), ("(ID)", "id")] if k in name), "en"
        )
        return {
            "game": "pokemon",
            "who": who,
            "name": name,
            "set_name": edition,
            "no": no,
            "lang": lang,
            "finish": r["Variance"].removeprefix("1st Edition "),
        }
    if game == "Magic: The Gathering":
        code = MTG.get(edition, "")
        if r["Variance"].lower() != "foil":
            raise ValueError("Check the Magic finish in the catalogue")
        name = name.split(" (")[0]
        return {
            "game": "mtg",
            "who": f"{name} {code or edition} #{no}",
            "name": name,
            "set_name": edition,
            "code": code,
            "no": no,
        }
    raise ValueError("Unsupported game")


def same_number(a: str, b: str) -> bool:
    return catalogue.number(a.split("/")[0]) == catalogue.number(b.split("/")[0])


def known_name(name: str, names: list[str]) -> bool:
    """Accept an exact name or the front face, including on a repeat import."""
    return any(name.casefold() in (n.casefold(), n.split(" // ")[0].casefold()) for n in names)


def candidates(card: dict, wants: list[dict]) -> list[dict]:
    if card["game"] == "mtg":
        if not card["code"]:
            raise ValueError("Check the Magic set in the catalogue")
        target = (card["code"].lower(), catalogue.number(card["no"]))
        found = [w for w in wants if printings.own(w) == target]
        for w in found:
            label = w["who"].casefold()
            name = card["name"].casefold()
            aliases = w.get("magic_names")
            known = known_name(name, aliases) if aliases else label.startswith(name + " ")
            if not known or re.search(r"\bnon[ -]?foil\b", label):
                raise ValueError("Check the Magic name or finish")
        return found
    exact = [
        w for w in wants if w["set"] == "PKM" and w["who"].casefold() == card["who"].casefold()
    ]
    if not exact:
        # A different translation, variant or 1st Edition at the same number needs a decision.
        for w in wants:
            name, _, edition = w["who"].partition(" · ")
            if w["set"] == "PKM" and edition.casefold() == card["set_name"].casefold():
                number = name.removesuffix(" 1st Edition").split()[-1:]
                if number and same_number(number[0], card["no"]):
                    raise ValueError("Check the language or edition")
    return exact


def grade(r: dict) -> str:
    m = re.match(r"^(PSA|BGS|CGC) (10(?:\.0)?|[1-9](?:\.[05])?)(?:\s|$)", r["Grade"])
    if not m or not re.fullmatch("[1-9][0-9]{0,2}", r["Quantity"]):
        raise ValueError("Check grade or quantity")
    return f"{m[1]} {m[2].removesuffix('.0')}" + (
        f" x{r['Quantity']}" if r["Quantity"] != "1" else ""
    )


def snapshot(c: sqlite3.Connection) -> tuple[list[dict], str]:
    rows = c.execute(
        "SELECT w.id,w.spec,w.enabled,w.updated,o.* FROM wants w LEFT JOIN owned o ON w.id=o.want_id ORDER BY w.id"
    ).fetchall()
    # Ignore volatile listing prices and sweep results. Include owner corrections and purchases.
    others = c.execute(
        "SELECT want_id,name,number FROM grading_cards WHERE owner != 'me' ORDER BY id"
    ).fetchall()
    wants = []
    for r in rows:
        w = json.loads(r["spec"])
        other = any(
            owner["want_id"] == r["id"]
            or (
                owner["want_id"] is None
                and owner["number"]
                and re.search(
                    rf"(?<!\w)0*{re.escape(catalogue.number(owner['number']))}(?!\w)",
                    w["who"],
                    re.I,
                )
                and w["who"].strip()
                and w["who"].split()[0].casefold() in owner["name"].casefold()
            )
            for owner in others
        )
        wants.append(
            w
            | {
                "_id": r["id"],
                "_owned": dict(r) if r["want_id"] else None,
                "_other": other,
                "_updated": r["updated"][:10],
            }
        )
    version = fingerprint(json.dumps([list(r) for r in [*rows, *others]]))
    return wants, version


def plan(rows: list[dict], wants: list[dict]) -> list[dict]:
    plans = []
    for i, r in enumerate(rows):
        item: dict = {
            "i": i,
            "name": f"{r['Product Name']} {r['Card Number']} · {r['Set']}",
            "day": r["day"],
            "action": "",
            "status": "Review",
        }
        plans.append(item)
        if r["Watchlist"].lower() == "true":
            item.update(status="Skipped", note="Watchlist")
            continue
        try:
            if r["Watchlist"].lower() != "false":
                raise ValueError("Missing watchlist status")
            card = printing(r)
            item.update(
                card=card,
                lookup="/catalogue?"
                + urlencode(
                    {
                        "game": card["game"],
                        "name": card["name"],
                        "code": card.get("code") or card["set_name"],
                        "no": card["no"],
                        "lang": card.get("lang", "en"),
                    }
                ),
            )
            matches = candidates(card, wants)
            if len(matches) > 1:
                raise ValueError("Several records match")
            if matches:
                item["id"] = matches[0]["_id"]
            item.update(grade=grade(r), usd=price(r["usd"]))
            if card["game"] == "pokemon":
                if card["finish"] not in catalogue.POKEMON_FINISHES.values():
                    raise ValueError("Check the Pokémon finish")
                known = matches[0].get("pokemon_finish") if matches else None
                if known and known != card["finish"]:
                    raise ValueError(f"CSV says {card['finish']}. Sleeper has {known}")
            if not matches:
                if card["game"] == "pokemon" and (
                    card["lang"] != "en"
                    or re.search(r"\([A-Z]{2}\)", card["name"])
                    or r["Variance"].startswith("1st Edition")
                ):
                    raise ValueError("Check language, edition or finish in the catalogue")
                item.update(status="New", action="new", note="Add to Owned")
                continue
            w = matches[0]
            holding = w["_owned"]
            missing_finish = card["game"] == "pokemon" and not w.get("pokemon_finish")
            if not holding:
                if w["_other"]:
                    raise ValueError("Another owner recorded in Grading")
                if w["_updated"] > r["day"]:
                    raise ValueError("This want changed after the export")
                if missing_finish:
                    raise ValueError("Set the Pokémon finish on the card before importing")
                item.update(status="Want", action="own", note="Move to Owned and stop watching")
                continue
            if holding["grade"] != item["grade"]:
                raise ValueError(f"Keep {holding['grade']} in Sleeper")
            if not item["usd"] or (holding["market_on"] or "") >= r["day"]:
                item.update(status="Current", note="No newer price")
            elif missing_finish:
                raise ValueError("Set the Pokémon finish on the card before importing")
            else:
                item.update(status="Price", action="price", note="Update market price only")
        except ValueError as exc:
            item.update(note=str(exc))
    keys = [p.get("id") or p.get("card", {}).get("who", "").casefold() for p in plans]
    counts = Counter(keys)
    for key, p in zip(keys, plans):
        if key and counts[key] > 1:
            p.update(status="Review", action="", note="Repeated printing in this CSV")
    return plans


def resolve(db: DB, item: dict, wallet_key: str = "") -> dict:
    """Only use art for an unambiguous printing. Never assign a near match."""
    card = item["card"]
    if card["game"] == "pokemon":
        try:
            found = catalogue.pokemon(db, "", card["set_name"], card["no"], card["lang"])
        except pokemon_sources.ERRORS:
            if not wallet_key:
                raise
            found = []
        if not found and wallet_key and card["lang"] == "en":
            found, _ = pokemon_sources.wallet(
                db,
                wallet_key,
                card["name"].split(" (")[0],
                card["set_name"],
                card["no"],
                "en",
                exact=True,
            )
    else:
        found = catalogue.magic(db, "", card["code"], card["no"])
    hits = [
        r
        for r in found
        if same_number(r["no"], card["no"])
        and (card["game"] != "mtg" or "foil" in r["finishes"])
        and (
            r["code"] == card["code"]
            if card["game"] == "mtg"
            else r["set_name"].casefold() == card["set_name"].casefold()
        )
        and known_name(
            card["name"].split(" (")[0], r.get("magic_names") or [r["name"].split(" // ")[0]]
        )
    ]
    if len(hits) != 1:
        return {}
    if hits[0].get("source") == "PokeWallet":
        if card["finish"] not in hits[0]["variants"]:
            return {}
        return hits[0] | {"finish": card["finish"]}
    return catalogue.details(db, hits[0], requested_finish=card.get("finish", ""))


def apply(c: sqlite3.Connection, chosen: list[dict]) -> None:
    for p in chosen:
        if p["action"] == "new":
            wid = catalogue.insert(c, p["spec"], False)
        else:
            wid = p["id"]
        if p["action"] != "price":
            DB.own(c, wid, p["grade"])
        if p["usd"]:
            c.execute(
                "UPDATE owned SET market_usd=?,market_on=? WHERE want_id=? AND (market_on IS NULL OR market_on<?)",
                (p["usd"], p["day"], wid, p["day"]),
            )
