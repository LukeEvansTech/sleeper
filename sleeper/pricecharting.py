"""PSA 10 and raw sales of every card, read from PriceCharting: eBay's sold search is closed to apps.

One page every few minutes: the list of a set's cards once a week, which says which page belongs
to which want, then the page of each want once a day. A page shows its latest 30 sales of each
grade with the eBay item and the price paid, best offers included. Raw ones are kept only for a want
that looks for raw copies. A refused read stops everything for a day.
"""

import datetime as dt
import html
import json
import logging
import re
import statistics
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable

from fieldkit import notify, scheduler

from . import groups, match, slab
from .config import Settings
from .db import DB
from .ebay_api import split_query

log = logging.getLogger(__name__)
SITE = "https://www.pricecharting.com"
EVERY = "1-58/3 * * * *"  # 480 reads a day, one each for that many cards
PAUSE = 10  # seconds between the parts of one read: a long set list, a card listed twice
REFUSED = "pricecharting_refused"  # kv: when the site last refused, until a read works again
REFUSALS = (403, 429)
FAILED = "pricecharting_failed"  # kv: reads that failed in a row
MAX_FAILED = 20  # an hour of them is as good as a refusal
MAX_PARTS = 60  # of one set list, 150 cards each; the longest seen has 19
NOT_FOIL = re.compile(r"\bno[nt]?\W*foil", re.I)
TOLD = "pricecharting_told"  # kv: that refusal was told
SETS_MTG = {
    "FIN": "magic-final-fantasy",
    "FIC": "magic-final-fantasy-commander",
    "FCA": "magic-final-fantasy-through-the-ages",
    "SLD": "magic-secret-lair-drop",
    "TLA": "magic-avatar-the-last-airbender",
    "TLE": "magic-avatar-the-last-airbender-eternal",
    "HOB": "magic-the-hobbit",
    "HOC": "magic-the-hobbit-eternal",
    "LTC": "magic-lord-of-the-rings-commander",
    "SPM": "magic-marvel-spider-man",
}
SETS_DBS = {
    "BT7": "dragon-ball-super-assault-of-the-saiyans",
    "TB1": "dragon-ball-super-the-tournament-of-power",
}
# Pokémon sets PriceCharting files under another name than the want does
SETS_PKM = {
    "sv 151": "scarlet-&-violet-151",
    "scarlet & violet base set": "scarlet-&-violet",
    "crown zenith galarian gallery": "crown-zenith",
    "brilliant stars trainer gallery": "brilliant-stars",
    "generations radiant collection": "generations",
    "legendary treasures radiant collections": "legendary-treasures",
    "chinese-gem pack vol. 3": "gem-pack-3",
    "chinese-collect 151 gathering": "151-collect",
    "chinese-collect 151 hope": "151-collect",
    "chinese-collect 151 journey": "151-collect",
    "chinese-collect 151 surprise": "151-collect",
    "japanese-legendary collection": "legendary-shine-collection",
}
MTG_NO = re.compile(r"\b([A-Z]{3}) #([\w-]+)", re.I)
PKM_NO = re.compile(r"\b([A-Z]{0,4}\d+[a-z]?)(?:/[\w-]+)?(?: 1st Edition)? · (.+)$")
DBS_NO = re.compile(r"^((?:BT|TB)\d+)-\d+")
LANGS = {"(JP)": "japanese", "(Japanese)": "japanese", "(CN)": "chinese", "(KR)": "korean"}
TABS = {"psa": "manual-only", "raw": "used"}  # the site's names for PSA 10 and ungraded
TAB = re.compile(r'<div[^>]*class="[^"]*completed-auctions-([\w-]+)')
ROW = re.compile(r'<tr[^>]*id="ebay-(\d+)"(.*?)</tr>', re.S)


def _get(path: str) -> str:
    req = urllib.request.Request(SITE + path, headers={"User-Agent": "sleeper"})
    with urllib.request.urlopen(req, timeout=60) as r:  # nosec B310 - fixed https host
        return r.read().decode(errors="replace")


def _number(no: str) -> str:
    return re.sub(r"(?<![0-9])0+(?=\d)", "", no.lower())


def lang_of(w: dict) -> str:
    """The language of a print, from the setting of the want or the mark in its name; "" for English."""
    lang = w.get("lang") or next((v for k, v in LANGS.items() if k in w["who"]), "")
    return "" if lang == "english" else lang


def card_of(w: dict) -> tuple[str, str] | None:
    """(PriceCharting's set, card number) of a want, or None for a card it does not list by set
    (Union Arena, and Magic promos)."""
    who = w["who"]
    if w.get("set") == "PKM":
        m = PKM_NO.search(who)
        if not m:
            return None
        lang = f"{lang_of(w)}-".lstrip("-")
        name = re.sub(r"\s*\([^)]*\)", "", m[2]).replace(":", "").strip().lower()
        slug = "promo" if "promo" in name else SETS_PKM.get(lang + name) or name.replace(" ", "-")
        return f"pokemon-{lang}{slug}", _number(m[1])
    if w.get("set") == "DBS":
        m = DBS_NO.match(who)
        return (SETS_DBS[m[1]], _number(m[0])) if m and m[1] in SETS_DBS else None
    m = MTG_NO.search(who)
    if m and m[1].upper() in SETS_MTG:
        return SETS_MTG[m[1].upper()], _number(m[2])
    return None


def _words(s: str) -> set[str]:
    return set(re.findall(r"\w+", s.lower().replace("'", "")))


def pages_of(w: dict, products: list[list[str]]) -> list[tuple[str, str]]:
    """(name, page) of each product that is the print of this want: the site lists some cards twice."""
    card = card_of(w)
    if not card:
        return []
    who = w["who"].lower()
    found = []
    for name, uri in products:
        base, _, no = name.rpartition("#" if "#" in name else " ")  # Dragon Ball names have no #
        kind = " ".join(re.findall(r"\[([^\]]*)\]", base)).lower()
        if _number(no.strip()) != card[1]:
            continue
        title = _words(re.sub(r"\[[^\]]*\]", "", base))
        if w.get("set") == "PKM":
            # the promo series share their numbers, so there the whole name must match
            mine = _words(re.sub(r"\([^)]*\)", "", PKM_NO.split(w["who"])[0].lower()))
            if not (title == mine if card[0].endswith("promo") else title & mine):
                continue
        found.append((name, uri, kind))
    if w.get("set") == "PKM":
        # a want from the catalogue keeps its finish apart from its name
        reverse = "reverse" in who or w.get("pokemon_finish") == "Reverse Holofoil"
        for mark, asked in (("1st", "1st edition" in who), ("reverse", reverse)):
            found = [f for f in found if (mark in f[2]) == asked]
        found = [f for f in found if not f[2]] or found
    elif w.get("set") == "DBS":
        found = [f for f in found if ("spr" in f[2]) == ("(sr)" not in who)]
    elif NOT_FOIL.search(who):
        found = [f for f in found if "foil" not in f[2]]
    else:
        surge = [f for f in found if "surge" in f[2]]
        if groups.NOT_SURGE.search(who):
            found = [f for f in found if f not in surge]
        elif match.wants_surge(w):  # some sets' surge foils are listed as plain "Foil"
            found = surge or found
        else:
            found = [f for f in found if f not in surge] or found
        found = [f for f in found if "foil" in f[2]] or found
    return [f[:2] for f in found]


def sales(page: str, kind: str = "psa") -> list[dict]:
    """The PSA 10 or raw sales on a card's page, eBay's only. The tab is there with no sales in it
    too, so a page without one is a bot check or a new layout."""
    tabs = list(TAB.finditer(page))
    at = [i for i, m in enumerate(tabs) if m[1] == TABS[kind]]
    if not at:
        raise ValueError(f"no {kind} tab on the page")
    end = tabs[at[-1] + 1].start() if at[-1] + 1 < len(tabs) else len(page)
    out = []
    rows = ROW.findall(page[tabs[at[-1]].start() : end])
    for item, row in rows:
        date = re.search(r'class="date">\s*(\d{4}-\d\d-\d\d)', row)
        usd = re.search(r'class="js-price"[^>]*>\s*\$([\d,.]+)', row)
        title = re.search(r"js-ebay-completed-sale.*?>(.*?)</a>", row, re.S)
        if date and usd and title:
            out.append(
                {
                    "item_id": item,
                    "date": date[1],
                    "usd": float(usd[1].replace(",", "")),
                    "title": re.sub(r"\s+", " ", html.unescape(title[1])).strip()[:200],
                }
            )
    if rows and not out:
        raise ValueError("no sale on the page can be read")
    return out


def keep(w: dict, page_name: str, rows: list[dict], kind: str = "psa") -> list[dict]:
    """The sales that are this print, by the rules its listings go by. Where the page does not say
    foil and the print also exists without, a title must. One far below the rest is another thing
    sold under the card's name."""
    if match.tcg_product(w):  # its TCGplayer copies need no star in their title either
        w = w | {"nostar": True}
    w = w | ({"lang": lang_of(w)} if lang_of(w) else {})
    unsure = w.get("foil") and "foil" not in page_name.lower()
    drop = "|".join(map(re.escape, split_query(dict(match.searches(w)).get(kind, ""))[1]))
    plain = NOT_FOIL.search(w["who"])
    out: list[dict] = [
        r | {"star": match.bucket(w, kind, r["title"])}
        for r in rows
        if match.keep(w, kind, r["title"], "")
        if match.says_foil(r["title"]) or not unsure
        if not (NOT_FOIL.search(r["title"]) and (w.get("foil") or match.says_foil(w["who"])))
        if not (match.says_foil(r["title"]) and plain)
        if not (drop and re.search(rf"\b({drop})\b", r["title"], re.I))
    ]
    floor = statistics.median(r["usd"] for r in out) * 0.4 if len(out) >= 5 else 0
    return [r for r in out if r["usd"] > floor and not r["star"].startswith("g")]


def _read_set(db: DB, slug: str, get: Callable[[str], str]) -> None:
    """Keep a set's list of cards. One that fails part way keeps the list of last week, and is
    tried again later; a set the site does not have is kept as empty."""
    db.run(
        "INSERT INTO price_sets (slug, tried_at) VALUES (?, datetime('now')) "
        "ON CONFLICT (slug) DO UPDATE SET tried_at = excluded.tried_at",
        slug,
    )
    products: list[list[str]] = []
    cursor = "0"
    path = f"/console/{urllib.parse.quote(slug, safe='&')}?sort=&when=none&format=json&cursor="
    try:
        for _ in range(MAX_PARTS):
            part = json.loads(get(path + cursor))
            products += [[str(p["productName"]), str(p["productUri"])] for p in part["products"]]
            after = str(part.get("cursor") or "")
            if not part["products"] or after in ("", cursor):
                break
            cursor = after
            time.sleep(PAUSE)
    except urllib.error.HTTPError as e:
        if e.code != 404 or products:
            raise
        log.warning("PriceCharting has no set %s", slug)
    db.run(
        "UPDATE price_sets SET products = ?, read_at = datetime('now') WHERE slug = ?",
        json.dumps(products),
        slug,
    )


def store(db: DB, w: dict, rows: list[dict], kind: str = "psa") -> int:
    """Add the sales not there yet, unless the want was deleted meanwhile. A listing that was
    rejected (blocked, another card's photo, not the slab it claims) is no sale of this card."""
    with db.tx() as c:
        if not c.execute("SELECT 1 FROM wants WHERE id = ?", (w["_id"],)).fetchone():
            return 0
        before = c.total_changes
        c.executemany(
            """INSERT OR IGNORE INTO sold (item_id, want_id, kind, star, usd, date, title)
               SELECT :item_id, :want_id, :kind, :star, :usd, :date, :title
               WHERE NOT EXISTS (SELECT 1 FROM blocked WHERE item_id = :item_id)
               AND NOT EXISTS (SELECT 1 FROM listings WHERE item_id = :item_id AND (
                   coalesce(json_extract(art, '$.verdict'), '') IN ('differs', 'unwanted')
                       AND coalesce(json_extract(art, '$.off'), :want_id) = :want_id
                   OR coalesce(json_extract(slab, '$.hold'), 0)
                   OR (coalesce(json_extract(slab, '$.grader'), '') = 'NONE'
                       AND coalesce(json_extract(slab, '$.sure'), 0))))""",
            [r | {"want_id": match.comp_id(w), "kind": kind} for r in rows],
        )
        return c.total_changes - before


def raw_sales(db: DB, w: dict, page: str) -> list[dict]:
    """The ungraded sales on a card's page, but for a listing whose photo showed another language."""
    read = db.all("SELECT item_id, slab FROM listings WHERE kind = 'raw' AND slab > ''")
    wrong = {r["item_id"] for r in read if slab.card_wrong(json.loads(r["slab"]), lang_of(w))}
    return [r for r in sales(page, "raw") if r["item_id"] not in wrong]


def read_card(db: DB, w: dict, slug: str, pages: list[tuple[str, str]], get: Callable) -> int:
    new = 0
    failed: list[Exception] = []
    raw = "raw" in dict(match.searches(w)) or match.tcg_product(w)
    for n, (name, uri) in enumerate(pages):
        if n:
            time.sleep(PAUSE)
        path = urllib.parse.quote(f"/game/{slug}/{uri}", safe="/&%")
        try:
            page = get(path)
            if raw:
                try:
                    new += store(db, w, keep(w, name, raw_sales(db, w, page), "raw"), "raw")
                except ValueError as e:  # the PSA 10 tab alone says whether the page was read
                    log.warning("PriceCharting page %s: %s", path, e)
            new += store(db, w, keep(w, name, sales(page)))
        except (OSError, ValueError) as e:  # the other page may work
            if getattr(e, "code", 0) in REFUSALS:
                raise
            log.warning("PriceCharting page %s: %s", path, e)
            failed.append(e)
    if failed and len(failed) == len(pages):
        raise failed[-1]
    return new


def step(db: DB, get: Callable[[str], str] = _get) -> str:
    """Read the one thing most due, and say what. "" when all is read for now."""
    wants = [(w, card[0]) for w in db.wants() if (card := card_of(w))]
    sets = {r["slug"]: r for r in db.all("SELECT * FROM price_sets")}
    now = dt.datetime.now(dt.UTC)

    def since(**ago: int) -> str:
        return (now - dt.timedelta(**ago)).strftime("%Y-%m-%d %H:%M:%S")

    for slug in dict.fromkeys(slug for _, slug in wants):
        r = sets.get(slug)
        if not r or (r["read_at"] < since(days=7) and r["tried_at"] < since(hours=6)):
            _read_set(db, slug, get)
            return f"set {slug}"
    done = {r["want_id"]: r["read_at"] for r in db.all("SELECT want_id, read_at FROM price_reads")}
    lists = {slug: json.loads(r["products"]) for slug, r in sets.items()}
    for w, slug in sorted(wants, key=lambda x: done.get(x[0]["_id"], "")):
        if done.get(w["_id"], "") > since(hours=20):
            return ""
        pages = pages_of(w, lists[slug])
        if not pages:
            continue
        # stamped first, so a page that cannot be read does not hold up the others
        db.run(
            "INSERT OR REPLACE INTO price_reads (want_id, page, read_at) "
            "VALUES (?, ?, datetime('now'))",
            w["_id"],
            f"{slug}/{pages[0][1]}",
        )
        return f"{w['who']}: {read_card(db, w, slug, pages, get)} new sales"
    return ""


def tick(db: DB, s: Settings, get: Callable[[str], str] = _get) -> None:
    """One read, unless the site refused one in the last day. A refusal, or an hour in which no
    read worked, stops it for a day and sends one alert."""
    refused = db.get(REFUSED, None)
    now = dt.datetime.now(dt.UTC)
    if refused and now - dt.datetime.fromisoformat(refused) < dt.timedelta(days=1):
        return
    try:
        did = step(db, get)
    except Exception as e:  # pylint: disable=broad-exception-caught
        log.warning("PriceCharting: %s: %s", type(e).__name__, e)
        failed = (db.get(FAILED, None) or 0) + 1
        db.put(FAILED, failed)
        if getattr(e, "code", 0) in REFUSALS or failed >= MAX_FAILED:
            db.put(REFUSED, dt.datetime.now(dt.UTC).isoformat())
            _tell(db, s)
        return
    if did:
        log.info("PriceCharting: %s", did)
        for key in (REFUSED, TOLD, FAILED):
            if db.get(key, None):
                db.put(key, None)


def _tell(db: DB, s: Settings) -> None:
    if db.get(TOLD, None):
        return
    sent = notify.send(
        s.common.apprise_urls,
        "Problem: no new sold prices",
        "PriceCharting refused Sleeper or cannot be read. It tries again once a day.",
        s.common.link("/runs"),
        "Open Runs",
        db=db,
        common=s.common,
    )
    if sent == "sent":  # marked only once it is, so a failed send is tried at the next refusal
        db.put(TOLD, True)


def watch(db: DB, s: Settings) -> None:
    if s.sold_prices:
        scheduler.start(EVERY, s.common.timezone, lambda: tick(db, s), name="sold prices")
