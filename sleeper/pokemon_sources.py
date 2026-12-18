"""Optional Pokémon catalogues. Only the server makes authenticated requests."""

from __future__ import annotations

import base64
import json
import re
from urllib.parse import urlencode

from fieldkit import images, net
from fieldkit.db import fingerprint

from . import catalogue
from .db import DB

DATA = "https://raw.githubusercontent.com/PokemonTCG/pokemon-tcg-data/master"
ERRORS = (net.RequestError, OSError, KeyError, TypeError, ValueError, AttributeError)
WALLET_LANGS = {"en": "eng", "ja": "jap"}


def numbered(value: str, query: str) -> bool:
    if not query:
        return True
    local, _, total = value.partition("/")
    wanted, _, printed = query.partition("/")
    return catalogue.number(local) == catalogue.number(wanted) and (
        not printed or (bool(total) and catalogue.number(total) == catalogue.number(printed))
    )


def dataset(db: DB, name: str, code: str, no: str) -> list[dict]:
    """Find one English set before reading its cards. This source doesn't verify finishes."""
    sets = catalogue.fetch(db, DATA + "/sets/en.json")
    matches = [
        s
        for s in sets
        if code.casefold()
        in {s["name"].casefold(), s["id"].casefold(), (s.get("ptcgoCode") or "").casefold()}
    ]
    if not matches:
        return []
    if len(matches) != 1 or not re.fullmatch(r"[a-zA-Z0-9_-]+", matches[0]["id"]):
        raise ValueError("Specify one set.")
    edition = matches[0]
    cards = catalogue.fetch(db, DATA + "/cards/en/" + edition["id"] + ".json")
    out = []
    for card in cards:
        label = card["number"]
        if label.isdigit() and edition.get("printedTotal"):
            label += "/" + str(edition["printedTotal"])
        if name.casefold() not in card["name"].casefold() or not numbered(label, no):
            continue
        out.append(
            {
                "game": "pokemon",
                "source": "Pokémon TCG Data",
                "name": card["name"],
                "code": edition["id"],
                "set_name": edition["name"],
                "no": label,
                "lang": "en",
                "set_key": "data:" + edition["id"],
                "finish": "",
                "art": catalogue.safe_image((card.get("images") or {}).get("large", "")),
            }
        )
    return out


def wallet_card(card: dict, languages: dict) -> dict:
    info = card["card_info"]
    lang = languages.get(str(info.get("set_id")))
    code = info.get("set_code")
    label = info.get("card_number")
    name = info.get("clean_name")
    if not (lang and label and code and name and info.get("product_type") == "card"):
        return {}
    edition = info["set_name"]
    prefix = re.match(r"^([A-Z]+[0-9.]+):\s*", edition)
    market = card.get("tcgplayer") or {}
    product = re.fullmatch(r"https://www\.tcgplayer\.com/product/([0-9]+)", market.get("url") or "")
    variants = [f for f in catalogue.POKEMON_FINISHES.values() if f in (info.get("variants") or [])]
    art = card.get("id") or ""
    link = (card.get("cardmarket") or {}).get("product_url") or ""
    return {
        "game": "pokemon",
        "source": "PokeWallet",
        "lang": lang,
        "name": name,
        "code": code,
        "set_name": edition[prefix.end() :] if prefix else edition,
        "set_key": "wallet:" + str(info["set_id"]),
        "alias": prefix[1] if prefix else "",
        "no": label,
        "finish": variants[0] if len(variants) == 1 else "",
        "variants": variants,
        "treatments": info.get("rarity") or "",
        "art": "",
        "image_id": (
            art
            if re.fullmatch(r"pk_[0-9a-f]{96}", art) and (card.get("images") or {}).get("languages")
            else ""
        ),
        "tcgplayer": int(product[1]) if product else None,
        "cardmarket_url": (
            link
            if link.startswith("https://www.cardmarket.com/en/Pokemon/Products/Singles/")
            else ""
        ),
        "quotes": [
            (p["sub_type_name"], p["market_price"])
            for p in market.get("prices") or []
            if p.get("sub_type_name") in variants
            and isinstance(p.get("market_price"), (int, float))
            and 0 < p["market_price"] < 1e8
        ],
    }


def wallet(
    db: DB, key: str, name: str, code: str, no: str, lang: str, *, exact: bool = False
) -> tuple[list[dict], bool]:
    """Check the set language because Japanese cards can have English descriptions."""
    if not key or lang not in WALLET_LANGS or not (name or no):
        return [], False
    query = " ".join(filter(None, (name, no.split("/")[0] if name else no)))
    cache = "wallet:" + fingerprint(query.casefold())
    cached = catalogue.recall(db, cache)
    if cached is None:
        languages = catalogue.recall(db, "wallet:sets")
        if languages is None:
            codes = {v: k for k, v in WALLET_LANGS.items()}
            languages = {
                str(s["set_id"]): codes.get(s["language"])
                for s in json.loads(catalogue.keyed(db, "pokewallet", key, "/sets"))["data"]
            }
            catalogue.remember(db, "wallet:sets", languages)
        data = json.loads(
            catalogue.keyed(
                db, "pokewallet", key, "/search?" + urlencode({"q": query, "limit": 100})
            )
        )
        cards = [wallet_card(c, languages) for c in data["results"]]
        limited = data["pagination"]["total_pages"] > 1
        cached = ([c for c in cards if c], limited)
        catalogue.remember(db, cache, cached)
    cards, limited = cached
    if exact and limited:
        return [], limited
    out = []
    for row in cards:
        if row["lang"] != lang or not numbered(row["no"], no):
            continue
        if code and code.casefold() not in (
            row["code"].casefold(),
            row["alias"].casefold(),
            row["set_name"].casefold(),
        ):
            continue
        if name.casefold() not in row["name"].casefold():
            continue
        out.append(row)
    return out, limited


def artwork(db: DB, key: str, ident: str) -> bytes:
    if not key or not re.fullmatch(r"pk_[0-9a-f]{96}", ident):
        raise ValueError("Invalid artwork.")
    cache = "wallet:art:" + ident
    cached = catalogue.recall(db, cache)
    if cached:
        return base64.b64decode(cached)
    jpeg = images.as_jpeg(catalogue.keyed(db, "pokewallet", key, "/images/" + ident + "?size=high"))
    if not jpeg:
        raise ValueError("Invalid artwork.")
    catalogue.remember(db, cache, base64.b64encode(jpeg).decode("ascii"), 1800)
    return jpeg


def search(
    db: DB, key: str, source: str, game: str, name: str, code: str, no: str, lang: str, start: int
) -> tuple[list[dict], bool]:
    """Prefer TCGdex for automatic lookups. Keep fallback results separate."""
    if game != "pokemon" or not any((name, code, no)):
        return catalogue.search(db, game, name, code, no, lang, start), False
    if max(map(len, (name, code, no))) > 100 or lang not in catalogue.LANGS:
        raise ValueError("Check the search terms.")
    if source == "data":
        if lang != "en" or not code:
            raise ValueError("Choose an English set.")
        return dataset(db, name, code, no), False
    eligible = bool(key and lang in WALLET_LANGS and (name or no))
    if source == "wallet":
        if not eligible:
            raise ValueError("Choose an English or Japanese card by name or number.")
        return wallet(db, key, name, code, no, lang)
    if source != "auto" or not eligible:
        return catalogue.pokemon(db, name, code, no, lang), False
    try:
        hits = catalogue.pokemon(db, name, code, no, lang)
    except ERRORS:
        backup = wallet(db, key, name, code, no, lang)
        if not backup[0]:
            raise
        return backup
    return (hits, False) if hits else wallet(db, key, name, code, no, lang)
