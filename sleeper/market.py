"""Evidence and calculations for market reports. No changes to deal or purchase data."""

from __future__ import annotations

import datetime as dt
import json
import math
import re
import sqlite3
import time
from collections import defaultdict
from statistics import median

from fieldkit.db import fingerprint

from . import match, value
from .config import Settings
from .db import DB

WINDOWS = (7, 30, 90)
DAY = 86400
PI = "PokeInvest"
LOCAL = "Sleeper"


def identity(w: dict) -> str:
    # A saved provider match must never migrate to a different printing after an edit.
    keys = (
        "set",
        "who",
        "family",
        "catalogue",
        "lang",
        "pokemon_finish",
        "foil",
        "cards",
        "tcgplayer",
        "cardmarket",
        "match",
        "q",
        "need",
        "id",
    )
    return fingerprint(json.dumps([w.get(k) for k in keys]))


def day(raw: object) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(raw))
    except ValueError:
        return None


def amount(raw: object) -> float | None:
    if isinstance(raw, bool):
        return None
    try:
        val = float(str(raw))
    except ValueError:
        return None
    return val if math.isfinite(val) and 0 < val < 1e8 else None


def check(c: sqlite3.Connection, w: dict) -> None:
    current = DB.read_want(c, w["_id"])
    if not current or identity(w) != identity(current):
        raise ValueError("Card changed")


def save(db: DB, w: dict, source: str, body: dict, *, previous: dict | None = None) -> None:
    with db.tx() as c:
        c.execute("BEGIN IMMEDIATE")
        check(c, w)
        if previous is not None:
            latest = c.execute(
                "SELECT checked,body FROM report_data WHERE want_id=? AND source=? AND identity=?",
                (w["_id"], source, identity(w)),
            ).fetchone()
            saved = json.loads(latest["body"]) | {"checked": latest["checked"]} if latest else {}
            if saved != previous:
                raise ValueError("Report changed")
        c.execute(
            "INSERT OR REPLACE INTO report_data VALUES(?,?,?,?,?)",
            (w["_id"], source, identity(w), int(time.time()), json.dumps(body)),
        )
        if source == PI and body.get("pop"):
            save_pop(c, w, body["id"], "-", body["pop"])


def save_pop(c: sqlite3.Connection, w: dict, source: str, star: str, pop: dict) -> None:
    if pop["total"] and 0 <= pop["gems"] <= pop["total"] and day(pop["day"]):
        c.execute(
            "INSERT OR REPLACE INTO report_pop VALUES (?,?,?,?,?,?,?)",
            (w["_id"], identity(w), source, star, pop["day"], pop["gems"], pop["total"]),
        )


def evidence(db: DB, w: dict) -> dict:
    return {
        r["source"]: json.loads(r["body"]) | {"checked": r["checked"]}
        for r in db.all(
            "SELECT * FROM report_data WHERE want_id=? AND identity=?", w["_id"], identity(w)
        )
    }


def target(w: dict) -> tuple[str, str]:
    grade = (w.get("_owned") or {}).get("grade", "PSA 10").split(" x")[0]
    single = match.print_of(w) if match.uses_stars(w) else None
    return grade, single[1] if single and single[1] else "-"


def bucket(grade: str, star: str) -> str:
    if grade == "PSA 10":
        return star
    if not re.fullmatch(r"PSA [1-9](?:\.5)?", grade):
        return "unsupported"
    return "g" + grade[4:] + ("s" + star if star != "-" else "")


def report_key(grade: str, star: str) -> tuple[str, str]:
    """Raw holdings use the printing's ungraded sales. Other graders stay separate from PSA."""
    if grade.casefold() == "raw":
        return "raw", star
    return "psa", bucket(grade, star)


def ledger(db: DB) -> dict:
    """Give the original ledger global precedence, even if its sale arrived second."""
    by: dict = defaultdict(list)
    with db.tx() as c:
        c.execute("BEGIN")
        seen = {r[0] for r in c.execute("SELECT item_id FROM blocked")}
        for r in c.execute("SELECT * FROM sold"):
            item = match.ebay_id(r["item_id"]) or r["item_id"]
            if item in seen:
                continue
            seen.add(item)
            by[r["want_id"], r["kind"], r["star"]].append(
                dict(r) | {"item_id": item, "source": LOCAL}
            )
        for r in c.execute(
            "SELECT s.* FROM report_sales s JOIN report_data d ON "
            "d.want_id=s.want_id AND d.identity=s.identity AND d.source=s.source "
            "WHERE s.product=json_extract(d.body,'$.id')"
        ):
            if r["item_id"] not in seen:
                by[r["want_id"], "extra", r["star"], r["identity"]].append(dict(r))
    return by


def sales(by: dict, w: dict, kind: str, star: str) -> list[dict]:
    rows = by.get((match.comp_id(w), kind, star), [])
    if kind == "psa":
        rows = rows + by.get((w["_id"], "extra", star, identity(w)), [])
    return rows


def stats(rows: list[dict], today: dt.date) -> dict:
    dated = []
    for row in rows:
        when = day(row["date"])
        if when and when <= today and amount(row["usd"]):
            dated.append(row | {"age": (today - when).days, "usd": float(row["usd"])})
    dated.sort(key=lambda r: (r["age"], r["item_id"]))
    age = dated[0]["age"] if dated else None
    windows = {}
    for days in WINDOWS:
        now = [x["usd"] for x in dated if x["age"] < days]
        prior = [x["usd"] for x in dated if days <= x["age"] < 2 * days]
        change = median(now) / median(prior) - 1 if min(len(now), len(prior)) >= 2 else None
        windows[days] = {
            "count": len(now),
            "median": median(now) if now else None,
            "change": change,
            "prior": len(prior),
        }
    count = windows[90]["count"]
    confidence = "No recent sales"
    if count and age is not None:
        confidence = (
            "Strong"
            if count >= 5 and age <= 14
            else "Fair" if count >= 3 and age <= 30 else "Limited"
        )
    return {"windows": windows, "age": age, "rows": dated, "confidence": confidence, **windows[90]}


def overview(db: DB, today: dt.date, owned: bool) -> list[dict]:
    by = ledger(db)
    holdings = db.owned()
    out = []
    reports = {r["want_id"]: r for r in db.all("SELECT * FROM report_data WHERE source=?", PI)}
    for w in db.wants():
        holding = holdings.get(w["_id"])
        if bool(holding) != owned or not (holding or w["_enabled"]):
            continue
        w["_owned"] = holding
        grade, star = target(w)
        summary = stats(sales(by, w, *report_key(grade, star)), today)
        ref = reports.get(w["_id"])
        pi = json.loads(ref["body"]) if ref and ref["identity"] == identity(w) else {}
        guide = pi.get("grades", {}).get(grade)
        summary["confidence"] = confidence(summary, guide)[0]
        out.append(
            {
                "w": w,
                "grade": grade,
                "star": star,
                "stats": summary,
                "review": bool(pi.get("choices")),
            }
        )
    return out


def local_pop(w: dict, star: str, rows: list[dict]) -> dict | None:
    gems, total = value.card_pop(w, star, rows)
    if not total or not 0 <= gems <= total:
        return None
    return {"gems": gems, "total": total, "source": LOCAL}


def snapshot(db: DB, today: dt.date) -> None:
    """One observation per day and printing, even after a restart. No remote requests."""
    pop = [dict(r) for r in db.all("SELECT * FROM pop")]
    owned = db.owned()
    records = []
    for w in db.wants():
        if w["_enabled"] or w["_id"] in owned:
            star = target(w)[1]
            point = local_pop(w, star, value.pop_for(pop, w))
            if point:
                records.append((w, star, point | {"day": today.isoformat()}))
    with db.tx() as c:
        c.execute("BEGIN IMMEDIATE")
        for w, star, point in records:
            check(c, w)
            save_pop(c, w, LOCAL, star, point)
        c.execute(
            "DELETE FROM report_pop WHERE day < ?", ((today - dt.timedelta(days=400)).isoformat(),)
        )


def population(
    db: DB, w: dict, data: dict, star: str, today: dt.date
) -> tuple[dict | None, list[dict]]:
    source = LOCAL
    pi = data.get(PI, {})
    if pi.get("id") and star == "-":
        source = pi["id"]
        current = pi["pop"] | {"source": PI} if pi.get("pop") else None
    else:
        current = local_pop(
            w, star, value.pop_for([dict(r) for r in db.all("SELECT * FROM pop")], w)
        )
    history = [
        dict(r)
        for r in db.all(
            "SELECT day,gems,total FROM report_pop WHERE want_id=? "
            "AND identity=? AND source=? AND star=? AND day<=? ORDER BY day",
            w["_id"],
            identity(w),
            source,
            star,
            today.isoformat(),
        )
    ]
    if source != LOCAL and history:
        current = history[-1] | {"source": PI}
    if source != LOCAL and not current:
        return population(db, w, {}, star, today)
    return current, history


def grading(
    s: Settings, pop: dict | None, set_rate: float | None, raw: float | None, ten: float | None
) -> dict:
    own = bool(pop and pop["total"] >= 10)
    rate = pop["gems"] / pop["total"] if pop and own else set_rate
    try:
        rate = float(rate) if rate is not None else None
    except (ValueError, TypeError):
        rate = None
    valid = rate is not None and 0 <= rate <= 1
    cost = raw + s.grading_fee + s.grading_ship if raw else None
    # The deal model allows 16% selling costs. Give lower grades zero resale credit.
    net = ten * 0.84 * rate - cost if cost and valid and ten and rate is not None else None
    return {
        "rate": rate if valid else None,
        "own": own,
        "cost": cost,
        "net": net,
        "break_even": cost / (0.84 * ten) if cost and ten else None,
        "roi": net / cost if net is not None and cost else None,
    }


def confidence(summary: dict, guide: dict | None) -> tuple[str, float | None]:
    if not guide or not summary["median"] or not guide.get("price"):
        return summary["confidence"], None
    gap = guide["price"] / summary["median"] - 1
    return ("Check prices" if abs(gap) > 0.2 else summary["confidence"]), gap
