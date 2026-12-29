"""Free market references. Store summaries separately from individual verified sales."""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import threading
import time
from collections.abc import Callable
from urllib.parse import urlencode

from fieldkit import notify

from . import cardtrader, catalogue, catalogue_quota, ebay_api, market, match, pricecharting, quota
from .config import Settings
from .db import DB, REPORT_RUNS
from .market import DAY, PI, amount, day, identity

LOG = logging.getLogger(__name__)
FX = "Frankfurter"
UA = "TCGCSV"
REGION = "eBay"
PI_HOST = "https://www.pokeinvest.io"
PROVIDER_LOCK = threading.Lock()
COMPARE_LOCK = threading.Lock()
GROUPS = {"UE09BT": 24065, "UE10BT": 24237, "UE15BT": 24507, "UE22BT": 24642, "UEX07BT": 24719}
LOT = re.compile(
    r"\b(?:lot|bundle of|pair|proxy|reprint|replica|orica|custom|digital|jumbo|set of|choose|pick your)\b",
    re.I,
)


def today() -> dt.date:
    return dt.datetime.now(dt.timezone.utc).date()


def fx(db: DB) -> dict:
    saved = db.get("reports.fx", {})
    stamp = day(saved.get("date"))
    return saved if stamp and 0 <= (today() - stamp).days <= 5 else {}


def exchange(db: DB) -> dict:
    """A single ECB rate. Do not silently use old quotes during an outage."""
    last = fx(db)
    if last and last["checked"] > time.time() - 23 * 3600:
        return last
    result = catalogue.request(
        "https://api.frankfurter.dev/v2/rates?base=USD&quotes=GBP&providers=ECB"
    )
    if result.status != 200:
        raise ValueError("Exchange rate unavailable")
    (row,) = result.json()
    stamp = day(row.get("date"))
    rate = amount(row.get("rate"))
    if (
        row.get("base") != "USD"
        or row.get("quote") != "GBP"
        or not rate
        or not stamp
        or not 0 <= (today() - stamp).days <= 5
    ):
        raise ValueError("Unusable exchange rate")
    data = {"date": stamp.isoformat(), "rate": rate, "checked": int(time.time())}
    db.put("reports.fx", data)
    return data


def poke(db: DB, path: str) -> dict:
    key = "reports.pi:" + path
    with PROVIDER_LOCK:
        cached = catalogue.recall(db, key)
        if cached is not None:
            return cached
        call = catalogue_quota.reserve(db, "pokeinvest")
        response = catalogue.request(PI_HOST + "/api/" + path)
        catalogue_quota.record(db, "pokeinvest", call, response)
        if response.status != 200:
            raise ValueError("PokeInvest unavailable")
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError("Invalid response")
        catalogue.remember(db, key, data)
        return data


def choices(db: DB, w: dict) -> list[dict]:
    """A search is a proposal only. The owner checks the set, language and treatment."""
    # Only send the public name, number and set. No private notes or search expressions.
    name, _, edition = w["who"].partition(" · ")
    name = re.sub(r"\([^)]*\)", "", name)
    term = re.sub(r"/[\w-]+", "", name).strip()
    if edition:
        term += " " + edition.partition("(")[0].strip()
    if not term:
        return []
    data = poke(db, "search?" + urlencode({"q": term[:100]}))
    return [
        {"id": c["id"], "name": c["name"], "set": c["set"], "url": c["page_url"]}
        for c in data["cards"][:15]
        if c.get("type") == "card"
        and re.fullmatch(r"pi_[0-9]+", str(c.get("id")))
        and str(c.get("page_url")).startswith(PI_HOST + "/card/")
    ]


def verified(data: dict, product: str) -> None:
    field = "pokeinvest_id" if product.startswith("pi_") else "tcgplayer_id"
    if str(data.get(field)) != product or not re.fullmatch(
        r"pi_[0-9]+", str(data.get("pokeinvest_id"))
    ):
        raise ValueError("Wrong product")


def point(data: dict) -> dict | None:
    stamp = day(data.get("psa_last_updated") or data.get("date"))
    gems = data.get("psa_10")
    total = data.get("psa_total", data.get("total"))
    if (
        not isinstance(gems, int)
        or not isinstance(total, int)
        or isinstance(gems, bool)
        or isinstance(total, bool)
    ):
        return None
    if stamp and stamp <= today() and total and 0 <= gems <= total:
        return {"day": stamp.isoformat(), "gems": gems, "total": total}
    return None


def prices(db: DB, product: str) -> dict:
    if not re.fullmatch(r"(?:pi_)?[0-9]{1,12}", product):
        raise ValueError("Invalid product")
    data = poke(db, "prices/" + product)
    verified(data, product)
    if data.get("currency") != "USD":
        raise ValueError("Unsupported currency")
    grades = {}
    for row in data["graded"]:
        price = amount(row.get("median_usd"))
        sold = day((row.get("newest_sale") or {}).get("date"))
        if (
            row.get("grader") == "PSA"
            and price
            and sold
            and sold <= today()
            and int(row.get("sales") or 0) > 0
        ):
            grades["PSA " + str(row["grade"])] = {
                "price": price,
                "date": sold.isoformat(),
                "basis": row.get("basis"),
                "count": int(row["sales"]),
                "days": row.get("window_days"),
            }
    return {
        "id": data["pokeinvest_id"],
        "name": data["name"],
        "set": data["set_name"],
        "product": data.get("tcgplayer_id"),
        "grades": grades,
        "pop": point(data.get("population") or {}),
        "raw": amount((data.get("ungraded") or {}).get("median_usd")),
    }


def refresh(db: DB, w: dict, selected: str = "") -> None:
    if w.get("set") != "PKM":
        raise ValueError("Not a Pokémon printing")
    old = market.evidence(db, w).get(PI, {})
    if selected and selected not in {c["id"] for c in old.get("choices", [])}:
        raise ValueError("Review the current matches")
    product = selected or old.get("id") or str(w.get("tcgplayer") or "")
    if product:
        data = prices(db, product)
    else:
        data = {"choices": choices(db, w)}
    market.save(db, w, PI, data, previous=old)


def disconnect(db: DB, w: dict) -> None:
    with db.tx() as c:
        c.execute("BEGIN IMMEDIATE")
        market.check(c, w)
        c.execute(
            "INSERT OR REPLACE INTO report_data VALUES(?,?,?,?,?)",
            (w["_id"], PI, identity(w), int(time.time()), json.dumps({"paused": True})),
        )
        c.execute("DELETE FROM report_sales WHERE want_id=? AND source=?", (w["_id"], PI))
        c.execute("DELETE FROM report_pop WHERE want_id=? AND source LIKE 'pi_%'", (w["_id"],))


def history(db: DB, w: dict, product: str) -> None:
    data = poke(db, "population-history/" + product)
    verified(data, product)
    if str(data.get("grader")).upper() != "PSA":
        raise ValueError("Wrong grader")
    with db.tx() as c:
        c.execute("BEGIN IMMEDIATE")
        market.check(c, w)
        if not c.execute(
            "SELECT 1 FROM report_data WHERE want_id=? AND source=? AND identity=? "
            "AND json_extract(body,'$.id')=?",
            (w["_id"], PI, identity(w), product),
        ).fetchone():
            raise ValueError("The report changed")
        for row in data["points"][-400:]:
            pop = point(row)
            if pop:
                market.save_pop(c, w, product, "-", pop)


def eligible(w: dict, grade: str, row: dict) -> dict | None:
    """A provider's internal sale_id never identifies an eBay transaction."""
    key = match.ebay_id(row.get("url"))
    title = str(row.get("title") or "")
    sold = day(row.get("date"))
    price = amount(row.get("price_usd"))
    if (
        not re.fullmatch(r"[0-9]{9,16}", key)
        or row.get("status") != "counted"
        or row.get("outlier") is not False
        or row.get("platform") != "eBay"
    ):
        return None
    if (
        row.get("grader") != "PSA"
        or "PSA " + str(row.get("grade")) != grade
        or not price
        or not sold
        or sold > today()
    ):
        return None
    if (
        not title
        or LOT.search(title)
        or row.get("sale_type") in ("best_offer", "offer")
        or match.PSA_HOPE.search(title)
        or match.OTHER_GRADER.search(title)
    ):
        return None
    if match.wrong_finish(w, title):
        return None
    if any("PSA " + m != grade for m in match.PSA_GRADE.findall(title.lower())):
        return None
    lang = pricecharting.lang_of(w)
    if any(rx.search(title) for name, rx in match.LANGS.items() if name != (lang or "english")):
        return None
    if not lang and match.FOREIGN.search(title):
        return None
    return {"item_id": key, "title": title[:240], "date": sold.isoformat(), "usd": price}


def candidates(db: DB, w: dict, product: str, grade: str) -> tuple[list[dict], int]:
    if not re.fullmatch(r"PSA (?:10|[1-9](?:\.5)?)", grade):
        raise ValueError("Pick a PSA grade")
    data = poke(db, "sales/" + product + "?" + urlencode({"grade": grade}))
    verified(data, product)
    if data.get("currency") != "USD":
        raise ValueError("Wrong currency")
    taken = {
        x[0]
        for x in db.all(
            "SELECT item_id FROM sold UNION SELECT item_id FROM report_sales "
            "UNION SELECT item_id FROM blocked UNION SELECT item_id FROM listings WHERE "
            "json_extract(art,'$.verdict') IN ('differs','unwanted') OR json_extract(slab,'$.hold')=1"
        )
    }
    found: dict[str, dict] = {}
    for row in data["sales"]:
        candidate = eligible(w, grade, row)
        if not candidate:
            continue
        key = candidate["item_id"]
        if key in taken:
            continue
        if key in found and found[key] != candidate:
            taken.add(key)
            del found[key]
        else:
            found[key] = candidate
    return list(found.values()), len(data["sales"]) - len(found)


def accept(db: DB, w: dict, product: str, grade: str, rows: list[dict]) -> int:
    """Claim each reviewed listing once, atomically. A later native sale supersedes it."""
    star = market.bucket(grade, "-")
    with db.tx() as c:
        c.execute("BEGIN IMMEDIATE")
        market.check(c, w)
        current = DB.read_want(c, w["_id"])
        if (
            not current
            or market.target(current)[0] != grade
            or not c.execute(
                "SELECT 1 FROM report_data WHERE want_id=? AND source=? AND identity=? "
                "AND json_extract(body,'$.id')=?",
                (w["_id"], PI, identity(w), product),
            ).fetchone()
        ):
            raise ValueError("The report changed")
        c.executemany(
            "INSERT OR IGNORE INTO report_sales "
            "SELECT :item_id,:wid,:identity,:source,:star,:usd,:date,:title,:product "
            "WHERE NOT EXISTS(SELECT 1 FROM sold WHERE item_id=:item_id) "
            "AND NOT EXISTS(SELECT 1 FROM blocked WHERE item_id=:item_id)",
            [
                r
                | {
                    "wid": w["_id"],
                    "identity": identity(w),
                    "source": PI,
                    "product": product,
                    "star": star,
                }
                for r in rows
            ],
        )
        return c.total_changes


def domestic(w: dict, country: str, items: list[dict], excluded: set[str]) -> list[dict]:
    """Only native fixed-price asks. Keep the titles visible for verification."""
    currency = {"GB": "GBP", "US": "USD"}[country]
    found = {}
    grade, star = market.target(w)
    number = pricecharting.PKM_NO.search(w["who"]) if w.get("set") == "PKM" else None
    if lang := pricecharting.lang_of(w):
        w = w | {"lang": lang}
    for item in items:
        key = match.ebay_id(item.get("legacyItemId") or item.get("itemId"))
        price = item.get("price") or {}
        total = amount(price.get("value"))
        options = item.get("buyingOptions") or []
        title = item.get("title") or ""
        if (
            not key
            or key in excluded
            or (item.get("itemLocation") or {}).get("country") != country
            or price.get("currency") != currency
            or price.get("convertedFromCurrency") not in (None, currency)
        ):
            continue
        if number and not re.search(
            r"(?<![a-z0-9])0*" + re.escape(number[1].lstrip("0")) + r"(?![a-z0-9])", title, re.I
        ):
            continue
        if not total or "FIXED_PRICE" not in options or "AUCTION" in options or LOT.search(title):
            continue
        if (
            not match.keep(w | {"grades": "any"}, "psa", title, title)
            or match.PSA_GRADE.findall(title.lower()) != [grade.removeprefix("PSA ")]
            or match.title_stars(w, title) != star
            or (w.get("foil") and not match.says_foil(title))
        ):
            continue
        found[key] = {"item_id": key, "title": title[:200], "price": total}
    return sorted(found.values(), key=lambda r: r["price"])[:5]


class BudgetReserved(ValueError):
    """Scheduled sweeps have first call on the remaining Browse allowance."""


def compare(db: DB, w: dict, s: Settings) -> None:
    grade, _ = market.target(w)
    searches = match.searches(w)
    if not s.ebay_api or not searches or market.bucket(grade, "-") == "unsupported":
        raise ValueError("An eBay search needs a PSA grade")
    query, drop = ebay_api.split_query(searches[0][1])
    query = match.PSA_GRADE.sub(grade, query.lower())
    if not match.PSA_GRADE.search(query.lower()):
        query += " " + grade
    with COMPARE_LOCK:
        saved = market.evidence(db, w).get(REGION, {})
        if saved.get("grade") == grade and saved["checked"] > time.time() - 6 * 3600:
            return
        if not quota.optional(db, s, regional=True):
            raise BudgetReserved("eBay balance unavailable or needed for sweeps")
        catalogue_quota.reserve(db, "regional")
        blocked = {r[0] for r in db.all("SELECT item_id FROM blocked")}
        result: dict = {"grade": grade}
        with ebay_api.BrowseAPI(s.ebay_client_id, s.ebay_client_secret, tries=1) as api:
            for country in ("GB", "US"):
                items = api.regional(query, country)
                keep = [
                    row
                    for row in items
                    if not any(
                        re.search(r"\b" + re.escape(x) + r"\b", row.get("title", ""), re.I)
                        for x in drop
                    )
                ]
                result[country] = domestic(w, country, keep, blocked)
        market.save(db, w, REGION, result)


def group_rows(group: int, path: str) -> list[dict]:
    response = catalogue.request(f"https://tcgcsv.com/tcgplayer/81/{group}/{path}")
    if response.status != 200:
        raise ValueError("TCGCSV unavailable")
    data = response.json()
    if not data.get("success") or not isinstance(data.get("results"), list):
        raise ValueError("Missing TCGCSV data")
    time.sleep(1)
    return data["results"]


def arena(db: DB, wants: list[dict]) -> None:
    """One download per tracked standard set. Never treat a promo as a booster card."""
    wanted: dict[str, list[tuple[dict, str, str]]] = {}
    for w in wants:
        label = re.fullmatch(
            r"(UEX?\d{2}BT)/([A-Z]+-\d-\d{3})(?:_p\d+)? ([A-Z]+★*)", str(w.get("cards", ""))
        )
        if label and label[1] in GROUPS and not pricecharting.lang_of(w):
            wanted.setdefault(label[1], []).append(
                (w, label[1] + "/" + label[2], label[3].replace("★", "*"))
            )
    for code, targets in wanted.items():
        group = GROUPS[code]
        products: dict[tuple, list] = {}
        for product in group_rows(group, "products"):
            tags = {x["name"]: x["value"] for x in product["extendedData"]}
            products.setdefault((tags.get("Number"), tags.get("Rarity")), []).append(product)
        prices_by_id: dict[int, list] = {}
        for row in group_rows(group, "prices"):
            if amount(row.get("marketPrice")):
                prices_by_id.setdefault(row["productId"], []).append(row)
        for w, number, rarity in targets:
            hits = products.get((number, rarity), [])
            if len(hits) != 1:
                continue
            product = hits[0]
            product_id = int(product["productId"])
            quotes = prices_by_id.get(product_id, [])
            if len(quotes) != 1 or (w.get("tcgplayer") and str(w["tcgplayer"]) != str(product_id)):
                continue
            q = quotes[0]
            market.save(
                db,
                w,
                UA,
                {
                    "product": product_id,
                    "name": product["name"],
                    "finish": q["subTypeName"],
                    "number": number,
                    "rarity": rarity,
                    "price": amount(q["marketPrice"]),
                },
            )


def active(db: DB) -> list[dict]:
    holdings = db.owned()
    return [
        w | {"_owned": holdings.get(w["_id"])}
        for w in db.wants()
        if w["_enabled"] or w["_id"] in holdings
    ]


def scheduled(db: DB, s: Settings | None, tasks: dict[str, Callable]) -> None:
    """Keep source failures off the sweep ledger. Alert once after three days of failures."""
    run_id = REPORT_RUNS.start(db)
    for source, task in tasks.items():
        try:
            task()
        except Exception as exc:
            LOG.warning("%s report refresh failed (%s)", source, type(exc).__name__)
            REPORT_RUNS.source(db, run_id, source, error=type(exc).__name__)
        else:
            REPORT_RUNS.source(db, run_id, source, count=1)
    REPORT_RUNS.finish(db, run_id, noun="report refresh")
    if s:
        notify.failing(db, s.common, run_id, REPORT_RUNS, path="/reports")


def health(db: DB) -> dict:
    latest = db.all(
        "SELECT s.name, r.started, s.error FROM report_run_sources s JOIN report_runs r ON r.id=s.run_id "
        "JOIN (SELECT name, MAX(run_id) AS latest FROM report_run_sources GROUP BY name) t "
        "ON t.name=s.name AND t.latest=s.run_id ORDER BY s.name"
    )
    return {r["name"]: {"day": r["started"][:10], "ok": not r["error"]} for r in latest}


def cardtrader_listings(
    db: DB, s: Settings, wants: list[dict], defaults: dict
) -> tuple[list[dict], list[tuple[int, str]]]:
    """Only a successful cache read may replace the last listings for that want."""
    rows, read = [], []
    if not s.cardtrader_token:
        return [], [(w["_id"], "ct") for w in wants]
    try:
        gbp = fx(db).get("rate")
    except Exception as exc:
        LOG.warning("CardTrader exchange rate unavailable (%s)", type(exc).__name__)
        return [], []
    for w in wants:
        try:
            rows.extend(cardtrader.collect(cardtrader.view(db, s, w), w, defaults, gbp))
        except Exception as exc:
            LOG.warning("CardTrader cache for want %s failed (%s)", w["_id"], type(exc).__name__)
        else:
            read.append((w["_id"], "ct"))
    return rows, read


def daily(db: DB, s: Settings | None = None) -> None:
    tasks: dict[str, Callable] = {
        "population": lambda: market.snapshot(db, today()),
        FX: lambda: exchange(db),
        UA: lambda: arena(db, active(db)),
    }
    if s and s.cardtrader_token:
        tasks[cardtrader.SOURCE] = lambda: cardtrader.daily(db, s)
    scheduled(db, s, tasks)


def hourly(db: DB, s: Settings | None = None) -> None:
    """One Pokémon request at most. Unlinked cards receive suggestions, never an automatic match."""
    if not catalogue_quota.status(db, "pokeinvest").ready:
        return
    records = {r["want_id"]: r for r in db.all("SELECT * FROM report_data WHERE source=?", PI)}
    attempts = db.get("reports.attempts", {})
    queue = []
    for w in active(db):
        if w.get("set") != "PKM":
            continue
        wid = w["_id"]
        record = records.get(wid)
        stamp = 0
        if record and record["identity"] == identity(w):
            stamp = record["checked"]
            body = json.loads(record["body"])
            if body.get("paused") or body.get("choices"):
                continue
            if "choices" in body and time.time() - stamp < 30 * DAY:
                continue
        stamp = max(stamp, attempts.get(str(wid), 0))
        if stamp <= time.time() - DAY:
            queue.append((stamp, not bool(w["_owned"]), wid, w))
    if queue:
        _, _, wid, w = min(queue)
        now = int(time.time())
        db.put(
            "reports.attempts",
            {k: t for k, t in attempts.items() if t > now - DAY} | {str(wid): now},
        )
        scheduled(db, s, {PI: lambda: refresh(db, w)})


def magic(db: DB, w: dict) -> None:
    from . import photos, printings

    ref = printings.own(w)
    if (
        not ref
        or not all(re.fullmatch(r"[a-z0-9-]{1,20}", s) for s in ref)
        or pricecharting.lang_of(w)
    ):
        raise ValueError("Missing English printing")
    code, no = ref
    card = catalogue.fetch(db, f"{photos.MTG_API}/{code}/{no}")
    if (
        card.get("set") != code
        or str(card.get("collector_number")).lower().lstrip("0") != no
        or card.get("lang") != "en"
        or (w.get("tcgplayer") and str(w["tcgplayer"]) != str(card.get("tcgplayer_id")))
    ):
        raise ValueError("Wrong printing")
    rows = []
    for key, label in (("usd", "Regular"), ("usd_foil", "Foil"), ("usd_etched", "Etched")):
        quote = amount((card.get("prices") or {}).get(key))
        if quote:
            rows.append({"finish": label, "price": quote})
    market.save(db, w, "Scryfall", {"name": card["name"], "code": code, "no": no, "quotes": rows})
