"""Worldwide English CardTrader offers on a printing, before delivery and fees."""

from __future__ import annotations

import json
import logging
import re
import threading
import time

from fieldkit import net

from . import catalogue, groups, market, match, pricecharting, printings, value
from .config import Settings
from .db import DB

SOURCE = "CardTrader"
API = "https://api.cardtrader.com/api/v2/"
LOCK = threading.Lock()
WEEK = 7 * market.DAY
RECHECK = 2 * WEEK
FIRST = re.compile(r"\b(?:1st|first) ed(?:ition)?\b", re.I)
# Manual checks and unsuccessful printing lookups can reuse the result for most of a day.
REFRESH_AFTER = 23 * 3600
# The evening sweep can run just before the next daily refresh. Keep yesterday's
# listings through that overlap, even on the longer day when the clocks change.
STALE_AFTER = 26 * 3600
BASE_SETS = {"FMA": "ue09bt", "EVA": "ue15bt", "CSM": "ue22bt", "AOT": "ue10bt"}
LOG = logging.getLogger(__name__)


class ShortPause(RuntimeError):
    """A temporary refusal with a short wait before the next permitted request."""


class MissingBlueprint(ValueError):
    """A product lookup returned 404 for a particular printing."""


def get(db: DB, token: str, path: str, **params):
    """Called under LOCK. Only GETs to the API host, with no redirects or credentials in URLs."""
    if not token or db.get("cardtrader.pause", 0) > time.time():
        raise RuntimeError("CardTrader unavailable")
    time.sleep(0.25)  # at most four calls per second across manual and scheduled lookups
    response = net.request(
        "GET",
        API + path,
        params=params,
        bearer=token,
        user_agent="Sleeper/1.0",
        retry=net.Retry(attempts=1, deadline=25),
        raise_for_status=False,
    )
    if response.status in (401, 403, 429, 503):
        retry = response.headers.get("retry-after", "")
        pause = int(retry) if retry.isdigit() else 3600 if response.status != 503 else 60
        db.put("cardtrader.pause", time.time() + max(1, pause))
        if response.status in (429, 503) and pause <= 120:
            raise ShortPause
    if response.status == 404 and path == "marketplace/products":
        raise MissingBlueprint
    if response.status != 200:
        raise RuntimeError(f"CardTrader HTTP {response.status}")
    return response.json()


def target(w: dict) -> tuple[int, str, str] | None:
    """Game, set and collector number. Keep Union Arena star variants distinct."""
    tag = w.get("set")
    if tag == "PKM":
        m = pricecharting.PKM_NO.search(w["who"])
        if m:
            edition = re.sub(r" \([^)]*\)$", "", m[2]).casefold()
            return 5, edition, catalogue.number(m[1])
        return None
    if tag in BASE_SETS:
        cards = w.get("cards", "")
        one = match.print_of(w)
        if one and one[1] and re.match(r"UEX?\d{2}BT/", cards):
            code = cards.split("/")[0].lower()
            stars = "" if one[1] == "-" else "★" * int(one[1])
            return 21, code, f"{code}-{one[0].lower()}{stars}"
        if re.fullmatch(r"\d{3}", cards):
            # A bare number on a character want covers the alternate art, never the base.
            return 21, BASE_SETS[tag], f"{BASE_SETS[tag]}-{cards}★"
        return None
    ref = printings.own(w)
    return (1, *ref) if ref else None


def sets(db: DB, token: str, game: int, code: str) -> list[int]:
    rows = catalogue.recall(db, "ct:sets")
    if rows is None:
        rows = get(db, token, "expansions")
        if not isinstance(rows, list) or not rows:
            raise ValueError("Missing expansions")
        catalogue.remember(db, "ct:sets", rows, WEEK)
    codes = {code}
    if game == 1:
        codes.add("c" + code)  # borderless and other collector treatments
        if code in ("fin", "fic"):
            codes.add("hfin")  # Chocobo Track is in the holiday release
        if code == "ltc":
            codes.add("ltch")
    return [
        int(r["id"])
        for r in rows
        if r["game_id"] == game
        and (r["code"].lower() in codes or (game == 5 and r["name"].casefold() == code))
    ]


def index(db: DB, token: str, expansion: int) -> dict:
    key = f"ct:set:{expansion}"
    cached = catalogue.recall(db, key)
    if cached is not None:
        return cached
    rows = get(db, token, "blueprints/export", expansion_id=expansion)
    if not isinstance(rows, list):
        raise ValueError("Missing blueprints")
    if not rows:
        catalogue.remember(db, key, {}, REFRESH_AFTER)
        return {}
    result: dict = {}
    for row in rows:
        number = (row.get("fixed_properties") or {}).get("collector_number")
        if "oversized" in (row.get("version") or "").lower():
            continue
        if number and row["expansion_id"] == expansion:
            no = catalogue.number(str(number).replace(" ", "").partition("/")[0])
            result.setdefault(no, []).append(
                {
                    "id": int(row["id"]),
                    "name": row["name"],
                    "version": row.get("version") or "",
                    "editions": any(
                        prop["name"] == "first_edition" and True in prop.get("possible_values", [])
                        for prop in row.get("editable_properties") or []
                    ),
                    "tcgplayer": row.get("tcg_player_id"),
                    "cardmarket": row.get("card_market_ids") or [],
                }
            )
    catalogue.remember(db, key, result, WEEK)
    return result


def matches(w: dict, card: dict) -> bool:
    if w.get("set") == "PKM":
        # A shared blueprint can carry both editions. Listings decide in that case.
        first = bool(FIRST.search(w["who"]))
        version = card["version"]
        if FIRST.search(version) and not first:
            return False
        if first and (
            "unlimited" in version.lower() or not (card.get("editions") or FIRST.search(version))
        ):
            return False
    if w.get("tcgplayer") and str(w["tcgplayer"]) != str(card["tcgplayer"]):
        return False
    if w.get("cardmarket") and str(w["cardmarket"]) not in map(str, card["cardmarket"]):
        return False
    if w.get("tcgplayer") or w.get("cardmarket"):
        return True
    # Hand-written wants often shorten a legendary creature's name. Match whole words.
    if "Action Point" in w["who"] and "Action Point" in card["name"] and match.print_of(w):
        return True
    name = re.split(r"\s(?:[A-Z0-9]{3,4} )?#| · ", w["who"])[0]
    name = pricecharting.PKM_NO.split(name)[0] if w.get("set") == "PKM" else name

    def words(value: str) -> str:
        return " " + " ".join(re.findall(r"\w+", value.casefold())) + " "

    wanted = words(name)
    actual = words(card["name"])
    return bool(actual.strip() and wanted.strip()) and (wanted in actual or actual in wanted)


def integer(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def resolve(db: DB, token: str, w: dict) -> dict | None:
    """Use a manual blueprint or require a single compatible printing."""
    if "cardtrader" in w:
        key = w["cardtrader"]
        return {"id": key, "name": w["who"], "version": ""} if integer(key) and key > 0 else None
    ref = target(w)
    if not ref:
        return None
    game, code, no = ref
    hits = [
        card
        for expansion in sets(db, token, game, code)
        for card in index(db, token, expansion).get(no, [])
        if matches(w, card)
    ]
    return hits[0] if len(hits) == 1 else None


def grade(description: str) -> str:
    """The graded flag is structured. The grade itself is only the seller's claim."""
    if match.OTHER_GRADER.search(description) or match.PSA_HOPE.search(description):
        return "Graded"
    grades = re.findall(r"\bpsa[\s:-]*(10|[1-9](?:\.5)?)(?:\.0)?\b(?![./-]\d)", description, re.I)
    return "PSA " + grades[0] if len(grades) == 1 else "Graded"


def offers(data: dict, blueprint: int) -> list[dict]:
    """An explicit empty array means sold out. A malformed response must preserve prior offers."""
    rows = data[str(blueprint)]
    if not isinstance(rows, list):
        raise ValueError("Missing offers")
    out = []
    for row in rows:
        if row["blueprint_id"] != blueprint or not isinstance(row["graded"], bool):
            raise ValueError("Wrong product")
        props, seller, price = row["properties_hash"], row["user"], row["price"]
        if {v for k, v in props.items() if k.endswith("_language")} != {"en"}:
            continue
        if props.get("signed") or props.get("altered") or row.get("bundle_size") not in (None, 1):
            continue
        cents, currency, qty = price["cents"], price["currency"], row["quantity"]
        if not integer(cents) or not integer(qty) or not re.fullmatch("[A-Z]{3}", currency):
            raise ValueError("Invalid price or quantity")
        if cents <= 0 or qty <= 0:
            continue
        out.append(
            {
                "id": int(row["id"]),
                "price": cents / 100,
                "currency": currency,
                "quantity": qty,
                "seller": str(seller.get("username") or "Unknown seller"),
                "country": str(seller.get("country_code") or "Unknown"),
                "zero": seller.get("can_sell_via_hub"),
                "condition": str(props.get("condition") or "Unspecified"),
                "kind": grade(row.get("description") or "") if row["graded"] else "Raw",
                "foil": props.get("mtg_foil"),
                "reverse": props.get("pokemon_reverse"),
                "first_edition": props.get("first_edition"),
                "name": row["name_en"],
            }
        )
    return sorted(out, key=lambda x: (x["currency"], x["price"], x["id"]))


def keep(w: dict, row: dict) -> bool:
    if w.get("set") == "PKM":
        if row.get("first_edition") is not bool(FIRST.search(w["who"])):
            return False
        finish = w.get("pokemon_finish")
        return not finish or row["reverse"] is (finish == "Reverse Holofoil")
    if w.get("foil") or groups.finish(w):
        return row["foil"] is True
    if re.search(r"\bnon[- ]?foil\b", w["who"], re.I):
        return row["foil"] is False
    return True


def key_for(w: dict) -> str:
    return f"ct:print:{market.identity(w)}:{w.get('cardtrader')}"


def refresh(db: DB, s: Settings, w: dict, *, since: float | None = None) -> None:
    token = s.cardtrader_token
    if not token or pricecharting.lang_of(w):
        raise ValueError("CardTrader needs an English printing")
    with LOCK:
        key = key_for(w)
        card = catalogue.recall(db, key)
        if card == {}:  # a recent lookup found no unique match
            return
        recheck = not card or time.time() >= card.get("recheck", 0)
        if recheck:
            card = resolve(db, token, w)
            if not card:
                catalogue.remember(db, key, {}, REFRESH_AFTER)
                return
        blueprint = card["id"]
        feed = f"ct:offers:{blueprint}"
        old = catalogue.recall(db, feed)
        cutoff = time.time() - REFRESH_AFTER if since is None else since
        if not old or old["checked"] <= cutoff:
            try:
                data = get(db, token, "marketplace/products", blueprint_id=blueprint, language="en")
            except MissingBlueprint:
                if old or "cardtrader" not in w:
                    raise  # a known printing disappeared: preserve its snapshot and report it
                catalogue.remember(db, key, {}, REFRESH_AFTER)
                return
            rows = offers(data, blueprint)
            catalogue.remember(db, feed, {"checked": int(time.time()), "rows": rows}, WEEK)
        if recheck:
            # Recheck after two weeks, but keep the last successful mapping for the
            # lifetime of its newest snapshot if either lookup fails at the boundary.
            card["recheck"] = int(time.time()) + RECHECK
            catalogue.remember(db, key, card, RECHECK + WEEK)


def view(db: DB, s: Settings, w: dict | None) -> dict | None:
    """No API calls on page load. Two wants can share a blueprint but differ in finish."""
    if not s.cardtrader_token or not w or pricecharting.lang_of(w):
        return None
    card = catalogue.recall(db, key_for(w))
    if not card:
        return {"unmatched": card is not None}
    blueprint = card["id"]
    data = catalogue.recall(db, f"ct:offers:{blueprint}") or {}
    # Apply this on read too, so existing snapshots and failed refreshes obey the filter.
    offers_here = [r for r in data.get("rows", []) if match.mint_condition(r.get("condition"))]
    unverified = 0
    if w.get("set") == "PKM":
        unverified = sum(
            r.get("first_edition") is None
            or (bool(w.get("pokemon_finish")) and r.get("reverse") is None)
            for r in offers_here
        )
    rows = [r for r in offers_here if keep(w, r)]
    if w.get("set") != "PKM":
        unverified = sum(r.get("foil") is None and not keep(w, r) for r in offers_here)
    age = int(time.time()) - data.get("checked", 0)
    return {
        "blueprint": blueprint,
        "url": f"https://www.cardtrader.com/en/cards/{blueprint}",
        "name": rows[0]["name"] if rows else card["name"],
        "version": card["version"],
        "rows": rows,
        "checked": data.get("checked"),
        "hours": age // 3600,
        "stale": age >= STALE_AFTER,
        "unverified": unverified,
    }


def daily(db: DB, s: Settings) -> None:
    # Only skip snapshots fresh enough to last until the next daily job. A manual
    # check last night must not leave stale prices on the card for most of tomorrow.
    since = time.time() - 3600
    retried = False
    failed = consecutive = 0
    after = db.get("cardtrader.after", 0)
    wants = db.wants(enabled_only=True)
    for w in sorted(wants, key=lambda x: x["_id"] <= after):
        if pricecharting.lang_of(w):
            continue
        try:
            try:
                refresh(db, s, w, since=since)
            except ShortPause:
                delay = db.get("cardtrader.pause", 0) - time.time()
                if retried or delay > 120:
                    raise
                retried = True
                # Wait outside the lock. A second refusal stops the batch as usual.
                time.sleep(max(0, delay))
                refresh(db, s, w, since=since)
            consecutive = 0
        except (
            net.RequestError,
            RuntimeError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
        ) as exc:
            failed += 1
            # A malformed printing says nothing about the next one. Back off for service failures.
            consecutive = (
                consecutive + 1 if isinstance(exc, (net.RequestError, RuntimeError)) else 0
            )
            LOG.warning("CardTrader want %s failed (%s)", w["_id"], type(exc).__name__)
            if consecutive >= 3 or db.get("cardtrader.pause", 0) > time.time():
                db.put("cardtrader.after", w["_id"])
                break
    else:
        if after:
            db.put("cardtrader.after", 0)
    if failed:
        raise RuntimeError("Incomplete CardTrader refresh")


def collect(snapshot: dict | None, w: dict, defaults: dict, gbp: float | None) -> list[dict]:
    """Turn fresh US and UK asks into listings. Seller location is independent of quote currency."""
    if not snapshot or not snapshot.get("checked") or snapshot["stale"]:
        return []
    stars = market.target(w)[1]
    if w.get("set") in BASE_SETS and re.fullmatch(r"\d{3}", w.get("cards") or ""):
        stars = "1"
    found = []
    for row in snapshot["rows"]:
        country = {"US": "US", "GB": "UK", "UK": "UK"}.get(row["country"])
        if not country:
            continue
        if row["currency"] == "USD":
            usd = row["price"]
        elif row["currency"] == "GBP" and gbp:
            usd = round(row["price"] / gbp, 2)
        else:
            continue  # no current USD conversion
        if row["kind"] == "Raw":
            if not w.get("raw", True):
                continue
            kind, bucket = "raw", stars
        else:
            bucket = market.bucket(row["kind"], stars)
            if bucket == "unsupported" or (bucket.startswith("g") and w.get("grades") != "any"):
                continue
            kind = "psa"
        finish = ""
        if row["foil"] is not None:
            finish = "foil" if row["foil"] else "non-foil"
        elif row["reverse"]:
            finish = "reverse holo"
        details = [f"CardTrader {country}", row["condition"], finish, row["seller"], w["who"]]
        listing = {
            "item_id": f"ct{snapshot['blueprint']}-{row['id']}",
            "kind": kind,
            "want_id": w["_id"],
            "title": " · ".join(filter(None, details))[:200],
            # Preserve the fields before a title truncates them or adds separators.
            "seller_info": json.dumps(
                {
                    "region": country,
                    "store": row["seller"],
                    "condition": row["condition"],
                    "finish": finish.capitalize() or None,
                }
            ),
            "usd": usd,
            "ship": None,
            "star": bucket,
            "auction": 0,
            "bids": "",
            "time_left": "",
            "ends": None,
            "obo": 0,
            "img": "",
            "cur": row["currency"],
            "cap": match.ceiling(w, kind, bucket, defaults),
        }
        found.append({**listing, "deal": value.wanted(listing)})
    return found
