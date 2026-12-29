"""Look up printings on demand. Only a chosen card becomes a Sleeper reference."""

from __future__ import annotations

import html
import json
import re
import sqlite3
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit

from fieldkit import images, net
from fieldkit.db import fingerprint

from . import catalogue_quota, ebay_api, match, photos, printings
from .db import DB

GAMES = [("pokemon", "Pokémon"), ("mtg", "Magic"), ("ua", "Union Arena")]
LANGS = {"en": "English", "ja": "Japanese", "zh-tw": "Traditional Chinese", "id": "Indonesian"}
TCG = "https://api.tcgdex.net/v2"
ART_HOSTS = {
    "images.pokemontcg.io",
    "assets.tcgdex.net",
    "cards.scryfall.io",
    "www.unionarena-tcg.com",
}
LIMIT = 24
SCRYFALL = threading.Lock()
FOILS = {
    "surgefoil": "Surge foil",
    "chocobotrackfoil": "Chocobo Track foil",
    "galaxyfoil": "Galaxy foil",
    "raisedfoil": "Raised foil",
    "neonink": "Neon ink",
    "halofoil": "Halo foil",
    "textured": "Textured foil",
}


def remember(db: DB, key: str, data: object, seconds: int = 86400) -> None:
    now = int(time.time())
    with db.tx() as c:
        c.execute("DELETE FROM catalogue_cache WHERE expires <= ?", (now,))
        c.execute(
            "INSERT OR REPLACE INTO catalogue_cache VALUES (?,?,?)",
            (key, json.dumps(data), now + seconds),
        )


def recall(db: DB, key: str):
    row = db.one(
        "SELECT body FROM catalogue_cache WHERE key=? AND expires>?", key, int(time.time())
    )
    return json.loads(row["body"]) if row else None


def fetch(db: DB, url: str, *, text: bool = False):
    key = "source:" + fingerprint(url)
    cached = recall(db, key)
    if cached is not None:
        return cached
    if url.startswith(photos.MTG_API + "/"):
        with SCRYFALL:
            if db.get(printings.REFUSED, 0) > time.time() - 3600:
                raise ValueError("Scryfall has asked for a pause.")
            response = request(url)
            if response.status in (403, 429):
                db.put(printings.REFUSED, time.time())
            time.sleep(printings.PAUSE)
    else:
        response = request(url)
    if response.status == 404 and url.startswith(photos.MTG_API + "/search?"):
        return {}
    if response.status != 200:
        raise ValueError("Card service unavailable.")
    value = response.body.decode("utf-8") if text else response.json()
    remember(db, key, value)
    return value


def request(url: str):
    return net.request(
        "GET",
        url,
        headers={"Accept": "application/json,*/*"},
        retry=net.Retry(attempts=1, deadline=12),
        user_agent="Sleeper/1.0",
        raise_for_status=False,
    )


KEYED_HOSTS = {"pokewallet": "https://api.pokewallet.io", "justtcg": "https://api.justtcg.com"}


PROVIDER_LOCKS = {service: threading.Lock() for service in KEYED_HOSTS}


def metered(db: DB, service: str, cache: str, load: Callable, seconds: int = 86400):
    """Only the first concurrent miss should spend a call. Cache normalized results."""
    cached = recall(db, cache)
    if cached is not None:
        return cached
    with PROVIDER_LOCKS[service]:
        cached = recall(db, cache)
        if cached is None:
            cached = load()
            remember(db, cache, cached, seconds)
        return cached


def keyed(db: DB, service: str, key: str, path: str) -> bytes:
    if not key:
        raise ValueError("Card service unavailable.")
    call = catalogue_quota.reserve(db, service)
    response = net.request(
        "GET",
        KEYED_HOSTS[service] + path,
        headers={"X-API-Key": key, "Accept": "application/json,*/*"},
        user_agent="Sleeper/1.0",
        retry=net.Retry(attempts=1, deadline=12),
        raise_for_status=False,
        redirects=0,
    )
    state = catalogue_quota.record(db, service, call, response)
    if response.status == 429 or (response.status == 503 and not state.ready):
        raise catalogue_quota.Limited(state)
    if response.status != 200:
        raise ValueError("Card service unavailable.")
    return response.body


def just_quotes(db: DB, key: str, product: int) -> list:
    """Only current, raw Near Mint quotes for this exact TCGplayer product."""

    def load():
        query = urlencode(
            {"tcgplayerId": product, "condition": "NM", "include_price_history": "false"}
        )
        cards = json.loads(keyed(db, "justtcg", key, "/v1/cards?" + query))["data"]
        return [
            (variant["printing"], variant["price"])
            for card in cards
            if str(card.get("tcgplayerId")) == str(product)
            for variant in card.get("variants") or []
            if variant.get("condition") == "Near Mint"
            and variant.get("priceStatus") == "current"
            and variant.get("printing")
            and isinstance(variant.get("price"), (float, int))
            and 0 < variant["price"] < 1e8
        ]

    return metered(db, "justtcg", f"justtcg:{product}", load)


def number(value: str) -> str:
    return value.lower().lstrip("0") or "0"


def safe_image(src: str) -> str:
    parts = urlsplit(src)
    return src if parts.scheme == "https" and parts.netloc in ART_HOSTS else ""


def pokemon(db: DB, name: str, code: str, no: str, lang: str) -> list[dict]:
    root = f"{TCG}/{lang}"
    sets = {s["id"]: s for s in fetch(db, root + "/sets")}
    args = {}
    if name:
        args["name"] = name
    if code:
        exact = [s for s in sets if code.casefold() == s.casefold()]
        args.update({"set.id": exact[0]} if exact else {"set.name": code})
    if no:
        args["localId"] = no.split("/")[0]
    rows = fetch(db, root + "/cards?" + urlencode(args))
    out = []
    for r in rows:
        local = r["localId"]
        sid = r["id"].removesuffix("-" + local)
        s = sets.get(sid, {})
        total = (s.get("cardCount") or {}).get("official")
        label = f"{local}/{total}" if total and local.isdigit() else local
        if no and (
            number(no.split("/")[0]) != number(local)
            or ("/" in no and no.partition("/")[2] != str(total))
        ):
            continue
        if (
            code
            and code.casefold() != sid.casefold()
            and code.casefold() not in s.get("name", "").casefold()
        ):
            continue
        out.append(
            {
                "game": "pokemon",
                "name": r["name"],
                "code": sid,
                "set_name": s.get("name", sid),
                "no": label,
                "lang": lang,
                "key": r["id"],
                "finish": "",
                "art": safe_image(r["image"] + "/high.png") if r.get("image") else "",
            }
        )
    return out


def magic(db: DB, name: str, code: str, no: str, start: int = 0) -> list[dict]:
    terms = [name] if name else []
    if code:
        terms.append(f"set:{code}" if code.isalnum() and len(code) <= 5 else f'set:"{code}"')
    if no:
        terms.append(f"cn:{number(no)}")
    url = photos.MTG_API + "/search?" + urlencode({"unique": "prints", "q": " ".join(terms)})
    result = fetch(db, url)
    rows = list(result.get("data", []))
    page = 1
    while result.get("has_more") and len(rows) <= start + LIMIT and rows and page < 60:
        page += 1
        result = fetch(db, url + f"&page={page}")
        if not result.get("data"):
            break
        rows.extend(result["data"])
    out = []
    for r in rows:
        face = (r.get("card_faces") or [r])[0]
        art = r.get("image_uris") or face.get("image_uris") or {}
        printed = (r.get("flavor_name") or face.get("flavor_name") or "").strip()
        base = r["name"]
        front = base.split(" // ")[0]
        aliases = [printed, base] if printed and printed.casefold() != front.casefold() else []
        finishes = r.get("finishes", [])
        special = next((v for k, v in FOILS.items() if k in r.get("promo_types", [])), "")
        finish = special or next(
            (f.title() for f in ("etched", "foil", "nonfoil") if f in finishes), ""
        )
        out.append(
            {
                "game": "mtg",
                "name": f"{printed} ({base})" if aliases else base,
                "magic_names": aliases,
                "code": r["set"].upper(),
                "set_name": r["set_name"],
                "no": r["collector_number"],
                "finish": finish,
                "finishes": finishes,
                "dual": "foil" in finishes and "nonfoil" in finishes,
                "treatments": ", ".join(r.get("frame_effects", []) + r.get("promo_types", [])),
                "art": safe_image(art.get("large") or art.get("normal", "")),
                "tcgplayer": r.get("tcgplayer_id"),
                "cardmarket": r.get("cardmarket_id"),
            }
        )
    return out


def arena(db: DB, name: str, code: str, no: str) -> list[dict]:
    # The official search indexes the base number, but returns every parallel.
    term = re.sub(r"_p\d+$", "", no, flags=re.I).split("/")[-1] or name or code
    page = fetch(
        db,
        photos.UA_SITE + "/na/cardlist/?search=true&freewords=" + quote(term, safe=""),
        text=True,
    )
    out = []
    for ident, src, title in re.findall(
        r'card_no=([^"]+)"><img[^>]*data-src="([^"?]+)[^>]*alt="[^ ]+ ([^"]*)"', page
    ):
        sid, _, card = ident.partition("/")
        title = html.unescape(title)
        if not card or code.upper() not in ident.upper() or name.casefold() not in title.casefold():
            continue
        if no and no.casefold() not in ident.casefold():
            continue
        out.append(
            {
                "game": "ua",
                "name": title,
                "code": sid,
                "set_name": card.split("-")[0],
                "no": card,
                "finish": "Parallel" if "_p" in card else "Base",
                "art": safe_image(photos.UA_SITE + src),
            }
        )
    return out


def search(
    db: DB, game: str, name: str, code: str, no: str, lang: str, start: int = 0
) -> list[dict]:
    if game not in dict(GAMES) or lang not in LANGS or max(map(len, (name, code, no))) > 100:
        raise ValueError("Check the game, language and search terms.")
    if not any((name, code, no)):
        return []
    if game == "mtg":
        return magic(db, name, code, no, start)
    if game == "ua":
        return arena(db, name, code, no)
    return pokemon(db, name, code, no, lang)


POKEMON_FINISHES = {"holo": "Holofoil", "normal": "Normal", "reverse": "Reverse Holofoil"}


def details(db: DB, row: dict, *, requested_finish: str = "") -> dict:
    if row["game"] == "ua":
        ident = row["code"] + "/" + row["no"]
        page = fetch(
            db,
            photos.UA_SITE + "/na/cardlist/detail_iframe.php?card_no=" + quote(ident, safe="/"),
            text=True,
        )
        rarity = re.search(r'class="rareData">([^<]*)<', page)
        return row | {"rarity": html.unescape(rarity[1]).strip() if rarity else ""}
    if row["game"] != "pokemon" or row.get("source"):
        return row
    data = fetch(db, f"{TCG}/{row['lang']}/cards/{quote(row['key'], safe='')}")
    if data.get("id") != row["key"]:
        raise ValueError("This printing is no longer available. Search again.")
    prices = data.get("pricing") or {}
    variants = data.get("variants") or {}
    finish = next(
        (
            k
            for k, label in POKEMON_FINISHES.items()
            if variants.get(k) and (not requested_finish or label == requested_finish)
        ),
        "",
    )
    if requested_finish and not finish:
        raise ValueError("The catalogue does not list this finish.")
    offers = prices.get("tcgplayer") or {}
    price = (
        offers.get({"holo": "holofoil", "reverse": "reverse-holofoil"}.get(finish, "normal")) or {}
    )
    return row | {
        "finish": POKEMON_FINISHES.get(finish, ""),
        "treatments": data.get("rarity", ""),
        "tcgplayer": price.get("productId"),
        "quotes": (
            [(POKEMON_FINISHES[finish], price["marketPrice"])]
            if finish
            and offers.get("unit") == "USD"
            and isinstance(price.get("marketPrice"), (float, int))
            and 0 < price["marketPrice"] < 1e8
            else []
        ),
        "cardmarket": (prices.get("cardmarket") or {}).get("idProduct"),
    }


def tag(code: str) -> str:
    return {"FIC": "FIN", "FCA": "FIN", "TLE": "TLA"}.get(code.upper(), code.upper())


def magic_terms(name: str) -> list[str]:
    """Keep eBay's OR syntax out of names. Preserve both Y'shtola and Yshtola."""
    short = match.unaccent(match.magic_short(name)).replace("’", "'")
    plain = re.sub(r"'s\b|\band\b", ",", short, flags=re.I)
    word = r"\w+(?:'\w+)*"
    term = max(re.findall(rf"{word}(?: +{word})*", plain), key=len, default="")
    joined = plain.replace("'", "").replace("-", "")
    compact = max(re.findall(r"\w+(?: +\w+)*", joined), key=len, default="")
    return [term, compact] if term != compact else [term]


def magic_search(names: list[str], ident: str, code: str) -> dict:
    """Ask eBay once for either name. Match the front-face names locally without subtitles."""
    terms = [term for name in names for term in magic_terms(name) if term]
    query = "(" + ",".join(f'"{term}"' for term in terms) + ") " + ident
    if len(query + " psa 10") > ebay_api.Q_MAX:
        words = dict.fromkeys(max(term.split(), key=len) for term in terms)
        query = "(" + ",".join(words) + ") " + ident
    if len(query + " psa 10") > ebay_api.Q_MAX:
        # Exceptionally long words leave room only for a short fragment of each name.
        limit = (ebay_api.Q_MAX - len(ident) - 11) // 2
        parts = [max(re.findall(r"\w+", name), key=len, default="")[:limit] for name in names]
        query = "(" + ",".join(parts) + ") " + ident
    return {
        "magic_names": names,
        "q": query + " psa 10",
        "rawq": query + " -psa -bgs -cgc -tag -graded",
        "nostar": True,
        # A suffix can identify a different printing, e.g. LTC 390z.
        "id": rf"(?<![\w/])(?:{re.escape(code)})?0*{re.escape(number(ident))}(?![\w★])",
    }


def spec(row: dict) -> dict:
    game, name, code, no = (row[k] for k in ("game", "name", "code", "no"))
    finish = row["finish"]
    ident = no.split("/")[0]
    query = name.split(" // ")[0].split(",")[0]
    out: dict = {
        "raw": False,
        "q": f"{query} {ident} psa 10",
        "match": max(re.findall(r"\w+", query), key=len, default=""),
        "id": rf"(?<!psa )(?<!psa)(?<!\d)0*{re.escape(number(ident))}(?!\d)",
    }
    if game == "pokemon":
        suffix = {"en": "", "ja": " (JP)", "zh-tw": " (CN)", "id": " (ID)"}[row["lang"]]
        out.update(set="PKM", who=f"{name}{suffix} {no} · {row['set_name']}")
        if finish:
            out["pokemon_finish"] = finish
        if row["lang"] != "en":
            out["lang"] = {"ja": "japanese", "zh-tw": "chinese", "id": "indonesian"}[row["lang"]]
            if row["lang"] == "id":
                out["q"] = f"{query} {ident} indonesian psa 10"
    elif game == "mtg":
        out.update(set=tag(code), who=f"{name} {code} #{no} {finish}".strip())
        if row.get("magic_names"):
            out.pop("match")
            out.update(
                magic_search(row["magic_names"], ident, code),
                magic_finish=finish,
                magic_set=row["set_name"],
            )
        if row.get("dual"):
            out.update(foil=True, need=r"^(?!.*\b(?:non[ -]?foil|regular)\b)")
    else:
        full = f"{code}/{no}"
        out = {
            "set": row["set_name"],
            "who": name + " · " + full,
            "cards": (full + " " + row.get("rarity", "")).strip(),
            "raw": False,
            "match": name,
        }
        if row["set_name"] not in photos.UA_TAGS:
            out["q"] = f"union arena {name} {no.split('_')[0]} psa 10"
    for key in ("tcgplayer", "cardmarket"):
        if row.get(key):
            out[key] = int(row[key])
    out["catalogue"] = identity(row)
    return out


def identity(row: dict) -> str:
    return "|".join(
        (
            row["game"],
            row.get("lang", "en"),
            row.get("set_key", row["code"]).lower(),
            number(row["no"].split("/")[0]),
        )
    )


def matching(wants: list[dict], row: dict) -> list[dict]:
    key = identity(row)

    def same(w: dict) -> bool:
        if w.get("catalogue") == key:
            return True
        if row["game"] == "mtg":
            return printings.own(w) == (row["code"].lower(), number(row["no"]))
        if row["game"] == "ua":
            return (row["code"], row["no"]) in photos.listed_in(w)
        if w.get("set") != "PKM":
            return False
        title, _, edition = w["who"].partition(" · ")
        if title.endswith(" 1st Edition"):
            return False
        lang = next(
            (v for k, v in [("(JP)", "ja"), ("(CN)", "zh-tw"), ("(ID)", "id")] if k in title), "en"
        )
        if lang != row["lang"]:
            return False
        if row.get("tcgplayer") and str(row["tcgplayer"]) == str(w.get("tcgplayer")):
            return True
        if edition.casefold() != row["set_name"].casefold():
            return False
        token = number(row["no"].split("/")[0])
        return bool(re.search(rf"(?<!\w)0*{re.escape(token)}(?:/\d+)?$", title, re.I))

    return [w for w in wants if same(w)]


def reference(row: dict, folder: Path, jpeg: bytes | None = None) -> str:
    """Only a provider's own URL. Store validated art locally before taking the database lock."""
    src = "wallet:" + row["image_id"] if jpeg else safe_image(row["art"])
    if not src:
        return ""
    name = fingerprint(src)[:24] + ".jpg"
    if row["game"] == "ua":
        name = Path(urlsplit(src).path).stem + ".jpg"
    if not re.fullmatch(r"[A-Za-z0-9_-]+\.jpg", name):
        raise ValueError("Invalid reference name.")
    dest = folder / name
    if not dest.is_file():
        jpeg = jpeg or images.as_jpeg(images.fetch(src))
        if not jpeg:
            raise ValueError("Invalid image.")
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as tmp:
            tmp.write(jpeg)
        Path(tmp.name).replace(dest)
    return name


def insert(c: sqlite3.Connection, fields: dict, enabled: bool) -> int:
    cur = c.execute(
        "INSERT INTO wants(spec, enabled) VALUES (?,?)", (json.dumps(fields), int(enabled))
    )
    return int(cur.lastrowid or 0)
