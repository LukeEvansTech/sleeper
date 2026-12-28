"""The daily summary: deals alerted since the last summary, auctions about to end, sweep health.

One gather() feeds both the /summary page and the email. The email embeds each card photo as an
inline attachment so it shows in clients that block remote images (Outlook does by default).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import threading
from dataclasses import replace

from fieldkit import design, images, mail, notify, people
from fieldkit import runs as ledger

from . import fresh, sweep
from .config import Settings
from .db import DB

log = logging.getLogger(__name__)

RATING_ORDER = {"great": 0, "good": 1, "unknown": 2, "fair": 3, "high": 4}
PART = (fresh.TRIGGER, "one card", "some cards")  # triggers of sweeps that read a few wants only
LAST_RUN = "summary_last_run"  # kv: the newest run the last sent summary covered
FIRST_FROM = "summary_first_from"  # kv: where the first summary starts, until one is sent
LAST_HTML = "summary_last_html"  # kv: the last sent email, with web photos
MAX_PHOTOS = 60  # download attempts per email
LOCK = threading.Lock()  # one gather-send-save at a time
MAX_CARDS = 40  # per section. The rest are a link to the Deals page.


def gather(db: DB, s: Settings, now: dt.datetime | None = None) -> dict:
    """What a summary would say right now; ``last_run`` is where the next one starts."""
    now = now or dt.datetime.now()
    # only finished runs: a running sweep may not have recorded its alerts yet
    newest = db.one("SELECT max(id) AS id FROM runs WHERE status != 'running'")
    last_run = int(newest["id"] or 0) if newest else 0
    after = db.get(LAST_RUN, None)
    if after is None:  # first summary: the day before the first look, kept until one is sent
        after = db.get(FIRST_FROM, None)
        if after is None:
            day_ago = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1)).strftime(
                "%Y-%m-%d %H:%M:%S"
            )
            first = db.one(
                "SELECT min(id) AS id FROM runs WHERE coalesce(finished, started) >= ?", day_ago
            )
            after = (first["id"] - 1) if first and first["id"] else last_run
            db.put(FIRST_FROM, after)
    after = int(after)

    wants = {w["_id"]: w for w in db.wants()}
    cmp, pop = sweep.context(db)
    live: list[dict] = []
    for row in db.all("SELECT * FROM feed_listings WHERE active = 1 AND deal = 1"):
        w = wants.get(row["want_id"])
        if not w:
            continue
        r = dict(row)
        if (json.loads(r["art"]) if r["art"] else {}).get("verdict") == "differs":
            continue  # the photo shows another print: alerts withhold these too
        if r["auction"] and r.get("ends") and r["ends"] < now.isoformat(timespec="minutes"):
            continue  # ended since the last sweep saw it
        r["want"] = w
        r["v"] = sweep.verdict_for(db, s, r, w, cmp, pop)
        live.append(r)
    alerted = {
        (a["item_id"], a["kind"])
        for a in db.all(
            "SELECT item_id, kind FROM run_alerts WHERE run_id > ? AND run_id <= ?", after, last_run
        )
    }

    # every listing first seen in this window that isn't one of the deals above, ended or not
    blocked = db.blocked()
    others: list[dict] = []
    for row in db.all(
        "SELECT * FROM feed_listings WHERE first_run > ? AND first_run <= ?", after, last_run
    ):
        w = wants.get(row["want_id"])
        if (
            not w
            or row["item_id"] in blocked
            or row["deal"]
            and (row["item_id"], row["kind"]) in alerted
        ):
            continue
        r = dict(row)
        art = json.loads(r["art"]) if r["art"] else {}
        if art.get("verdict") == "differs" or art.get("off"):  # off: another printing
            continue
        r["want"] = w
        r["v"] = sweep.verdict_for(db, s, r, w, cmp, pop)
        others.append(r)
    others.sort(key=lambda r: (r["kind"] != "psa", r["want"]["who"], r["v"].total))

    def best(r: dict) -> tuple:
        return (RATING_ORDER.get(r["v"].rating, 9), r["v"].total)

    new = sorted((r for r in live if (r["item_id"], r["kind"]) in alerted), key=best)
    soon = (now + dt.timedelta(days=1)).isoformat(timespec="minutes")
    ending = sorted(
        (
            r
            for r in live
            if r["auction"] and r.get("ends") and now.isoformat() <= r["ends"] <= soon
        ),
        key=lambda r: r["ends"],
    )
    runs = db.all(
        "SELECT status, trigger FROM runs WHERE id > ? AND id <= ?",
        after,
        last_run,
    )
    full = [r["status"] for r in runs if r["trigger"] not in PART]
    unread = ""
    if not runs:
        unread = "No sweeps ran since the last summary."
    elif not full:
        unread = "No full sweep ran since the last summary."
    elif not {"success", "partial"} & set(full):
        unread = "No full sweep could read eBay since the last summary."
    return {
        "now": now,
        "new_graded": [r for r in new if r["kind"] == "psa"],
        "new_raw": [r for r in new if r["kind"] == "raw"],
        "new_count": len(new),
        "new_other": others,
        "ending": ending,
        "live": len(live),
        "live_graded": sum(1 for r in live if r["kind"] == "psa"),
        "live_raw": sum(1 for r in live if r["kind"] == "raw"),
        "unread": unread,  # why it cannot say nothing is new; "" when a full sweep worked
        "last_run": last_run,
    }


def subject(g: dict) -> str:
    if not g["new_count"]:
        more = f", {len(g['new_other'])} other new listings" if g.get("new_other") else ""
        what = "wants not checked" if g["unread"] else "no new deals"
        return f"Sleeper: {what}, {g['live']} still live{more}"
    parts = [
        f"{len(g[k])} {label}"
        for k, label in (("new_graded", "graded"), ("new_raw", "raw"))
        if g[k]
    ]
    n = g["new_count"]
    more = f", {len(g['new_other'])} other new listings" if g.get("new_other") else ""
    return f"Sleeper: {n} new deal{'s' if n != 1 else ''} ({', '.join(parts)}){more}"


def _thumb(url: str) -> bytes | None:
    """A small JPEG of the listing photo, or None (the card shows without one)."""
    if not url.startswith("https://i.ebayimg.com/"):
        return None
    try:
        return mail.thumb(images.fetch(re.sub(r"s-l\d+\.", "s-l225.", url)), 225)
    except (OSError, ValueError):
        return None


def render_html(template, g: dict, img, link, count: int) -> str:
    """Keep the full preview and saved web copy even when the inbox needs compact rows."""
    context = {"g": g, "img": img, "link": link, "cap": MAX_CARDS, "title": subject(g)}
    look = design.mail("sleeper")
    if img is web_img:
        return template.render(d=look, **context)
    return mail.render(template, count=count, d=look, **context)


def send(s: Settings, g: dict, render) -> str:
    """Send the email; 'sent' or 'failed: <reason>'. ``render(g, img)`` returns (html, text)."""
    photos = mail.Photos(domain="sleeper", limit=MAX_PHOTOS + 1)
    photos.add("icon", design.icon_jpeg("sleeper"))  # the header's, beside the cards' photos
    shown = g["ending"][:MAX_CARDS] + g["new_graded"][:MAX_CARDS] + g["new_raw"][:MAX_CARDS]
    shown += g.get("new_other", [])[:MAX_CARDS]
    tried: set[str] = set()
    misses = 0
    for r in shown:
        if r["img"] in tried or len(tried) >= MAX_PHOTOS or misses >= 3:
            continue  # three misses in a row: the CDN is down, send without photos
        tried.add(r["img"])
        misses = 0 if photos.add(r["img"], _thumb(r["img"])) else misses + 1
    html, text = render(g, lambda r: photos.src(r["img"]))
    return mail.send(
        s.common.smtp_host,
        s.common.smtp_port,
        s.common.mail_from,
        s.common.mail_to,
        subject(g),
        html,
        text,
        photos,
        from_name="Sleeper",
    )


def web_img(r: dict) -> str:
    """The listing photo from eBay's CDN, for the web copy of an email."""
    src = r["img"] or ""  # the mail's icon is an inline part only, so the web copy has none
    return re.sub(r"s-l\d+\.", "s-l225.", src) if src.startswith("http") else ""


def _settled(db: DB, s: Settings, wait: float = 3600) -> dict | None:
    """gather() once no sweep is running, in this server or a CLI one; None after ``wait``."""
    with ledger.only(db, wait=wait) as mine:
        return gather(db, s) if mine else None


def run(db: DB, s: Settings, render) -> str:
    """Gather once sweeps settle, send, and move the start point on only when the email went."""
    if not people.addressed(db, s.common).mail_on:
        return "off"
    with LOCK:
        g = _settled(db, s)
        # Whoever has opted in by now: that can be an hour later.
        s = replace(s, common=people.addressed(db, s.common))
        if not s.common.mail_on:
            return "off"
        if g is None:
            why = "a sweep ran for over an hour"
            res = f"failed: {why}"
            notify.failed(db, s.common, why, "mail")
        else:
            res = send(s, g, render)
            # a sent mail links to its saved copy; /summary has moved on to the next one by then
            page = "/summary/last" if res == "sent" else "/summary"
            notify.keep(db, subject(g), "", res, link=s.common.link(page), common=s.common)
            if res == "sent":
                db.put(LAST_RUN, g["last_run"])
                db.put(LAST_HTML, render(g, web_img)[0])  # the copy "This email on the web" opens
        db.put("summary_last_result", f"{dt.datetime.now().isoformat(timespec='minutes')} {res}")
    log.info("summary email: %s", res)
    return res
