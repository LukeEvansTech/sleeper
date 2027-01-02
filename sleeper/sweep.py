"""One sweep: search eBay for every enabled want, record listings and sales, check photos, alert.

Ledger rule: a listing is marked alerted only after its alert was sent, so a failed send is retried
on the next sweep instead of being lost.
"""

from __future__ import annotations

import datetime as dt
import functools
import json
import logging
import time
from typing import Any, Callable, Protocol

from fieldkit import notify, runs
from fieldkit.llm import LLM

from . import (
    ending,
    fresh,
    health,
    match,
    outcomes,
    photos,
    pictures,
    printings,
    rows,
    slab,
    snipes,
    tcgplayer,
    value,
)
from .config import Settings
from .db import DB, RETIRE_PAUSED
from .ebay import Browser
from .ebay_api import BrowseAPI, SearchRows, full_size, same_gallery
from .quota import PHOTO_CALLS
from .report_sources import cardtrader_listings


class Source(Protocol):
    """Where searches go: the headless browser or the Browse API (same URLs in, same rows out)."""

    def __enter__(self) -> "Source": ...

    def __exit__(self, *exc: object) -> None: ...

    def search(self, url: str) -> list[dict] | None: ...

    def item_photos(self, item_id: str) -> list[str]: ...


log = logging.getLogger(__name__)


def collect(
    b: Source,
    w: dict,
    blocked: set[str],
    defaults: dict,
    today: str,
    sold_too: bool,
    cache: dict | None = None,
):
    """(listings, sold, ok_kinds, failed_kinds) for one want.

    ``cache`` holds this sweep's search results by URL: the prints split from one card share a query,
    so eBay is asked once and each print filters the same rows."""
    found, sold = [], []
    ok: list[str] = []
    failed: list[str] = []
    cache = {} if cache is None else cache

    def fetch(url: str) -> SearchRows | None:
        if url not in cache:
            got, seen = b.search(url), dt.datetime.now()
            # countdowns count from the fetch, not from when a sibling print reuses the rows
            if got is None:
                cache[url] = None
            else:
                saved = SearchRows({**r, "seen": seen} for r in got)
                if isinstance(got, SearchRows):
                    saved.partial, saved.cut = got.partial, got.cut
                cache[url] = saved
        return cache[url]

    for kind, q in match.searches(w):
        got = fetch(match.live_url(kind, q))
        if got is None:
            failed.append(kind)
            continue
        past: list[dict] = (fetch(match.search_url(q, sold=True)) if sold_too else None) or []
        sold += rows.read(past, blocked, functools.partial(rows.sale, w, kind, today))[0]
        kept, skipped = rows.read(got, blocked, functools.partial(rows.listing, w, kind, defaults))
        found += kept
        # not read in full: the search retires no listing, as the skipped one may be tracked
        (failed if skipped or got.partial else ok).append(kind)
    found += tcgplayer.collect(w, blocked, defaults, cache, ok, failed)
    return found, sold, ok, failed


def fit(f: dict, w: dict, matched: int | None) -> tuple:
    """Sort key for the print a listing belongs to, best first.

    A photo already matched to a print wins; then a title naming the print's number, then its star
    count; then the lowest ceiling, so a listing the title and photo can't place never becomes a deal
    on the strength of a sibling's higher ceiling."""
    one = match.print_of(w)
    title = f["title"]
    named = starred = False
    if one:
        num, star = one
        named = num in {n.upper() for n in match.TITLE_NO.findall(title)} or num in set(
            match.BARE_NO.findall(title)
        )
        starred = match.stated_stars(title) == star != "-"
    cap = f["cap"] if f["cap"] is not None else -1.0
    return (w["_id"] != matched, not named, not starred, cap, w["_id"])


def assign(db: DB, found: list[dict], wants: dict[int, dict]) -> dict[tuple[str, str], dict]:
    """One want per listing: the prints split from one card can all claim the same listing."""
    cands: dict[tuple[str, str], list[dict]] = {}
    for f in found:
        cands.setdefault((f["item_id"], f["kind"]), []).append(f)
    matched = {}
    for r in db.all("SELECT item_id, kind, want_id, art FROM listings WHERE art IS NOT NULL"):
        if json.loads(r["art"]).get("verdict") == "match":
            matched[(r["item_id"], r["kind"])] = r["want_id"]
    live = {x["_id"]: x for x in db.wants()}
    out = {}
    for key, fs in cands.items():
        fs = [f for f in fs if f["want_id"] in wants] or fs
        m = matched.get(key)
        if (
            m is not None
            and m in live
            and m not in wants
            and match.keep(live[m], fs[0]["kind"], fs[0]["title"], fs[0]["title"])
        ):
            continue  # its photo placed it on a print this sweep didn't search; leave it there
        ranked = sorted(
            (fit(f, wants.get(f["want_id"], {"_id": f["want_id"]}), m), i) for i, f in enumerate(fs)
        )
        out[key] = fs[ranked[0][1]]
    return out


def store(db: DB, run_id: int, found: list[dict], sold: list[dict], searched: list[tuple]) -> None:
    now = dt.datetime.now().isoformat(timespec="seconds")
    wants = db.wants()
    live = {w["_id"] for w in wants}  # a want deleted mid-sweep must not come back
    blocked = db.blocked()  # nor a listing blocked mid-sweep
    found = [f for f in found if f["want_id"] in live and f["item_id"] not in blocked]
    sold = [x for x in sold if x["want_id"] in live | {match.comp_id(w) for w in wants}]
    searched = [x for x in searched if x[0] in live]
    with db.tx() as c:
        c.create_function("full_size", 1, full_size)
        c.create_function("same_gallery", 2, same_gallery)
        for s in sold:
            c.execute(
                "INSERT OR IGNORE INTO sold (item_id, want_id, kind, star, usd, date, title) "
                "VALUES (:item_id, :want_id, :kind, :star, :usd, :date, :title)",
                s,
            )
        for f in printings.free(db, found):
            c.execute(
                """INSERT INTO listings (item_id, kind, want_id, title, usd, ship, star, auction, bids,
                       time_left, obo, img, cap, deal, first_seen, last_seen, first_run, last_run,
                       low_usd, active, ends, cur, gallery, seller_info)
                   VALUES (:item_id, :kind, :want_id, :title, :usd, :ship, :star, :auction, :bids,
                       :time_left, :obo, :img, :cap, :deal, :now, :now, :run, :run, :usd,
                       NOT EXISTS (SELECT 1 FROM outcomes o WHERE o.item_id = :item_id
                                   AND o.status IN ('sold', 'unsold')), :ends, :cur, :gallery, :seller_info)
                   ON CONFLICT(item_id, kind) DO UPDATE SET
                       want_id = excluded.want_id, title = excluded.title, usd = excluded.usd,
                       ship = excluded.ship, star = excluded.star, auction = excluded.auction,
                       bids = excluded.bids, time_left = excluded.time_left, obo = excluded.obo,
                       ends = excluded.ends, cur = excluded.cur, img = excluded.img, cap = excluded.cap,
                       seller_info = excluded.seller_info,
                       gallery = coalesce(nullif(excluded.gallery, ''), gallery),
                       pic = CASE WHEN excluded.img = listings.img THEN listings.pic ELSE '' END,
                       changed_photo = listings.changed_photo OR full_size(excluded.img) != full_size(listings.img)
                            OR CASE WHEN '' IN (listings.gallery, excluded.gallery) THEN 0
                                    ELSE NOT same_gallery(listings.gallery, excluded.gallery) END,
                       -- a browser search reads no gallery: what was kept stays
                       gallery_pics = CASE WHEN excluded.gallery IN (gallery, '') THEN gallery_pics ELSE '' END,
                       deal = CASE WHEN EXISTS (SELECT 1 FROM outcomes o WHERE o.item_id = listings.item_id
                                  AND o.status IN ('sold', 'unsold'))
                                  -- an auction already over keeps its rated flag: no rating follows
                                  OR (excluded.ends IS NOT NULL AND excluded.ends < substr(:now, 1, 16))
                                  THEN listings.deal ELSE excluded.deal END,
                       last_seen = excluded.last_seen, last_run = excluded.last_run,
                       low_usd = min(listings.low_usd, excluded.usd),
                       active = NOT EXISTS (SELECT 1 FROM outcomes o WHERE o.item_id = listings.item_id
                                            AND o.status IN ('sold', 'unsold'))
                                AND NOT (excluded.ends IS NOT NULL
                                         AND excluded.ends < substr(:now, 1, 16))""",
                {"gallery": "", "seller_info": None, **f, "now": now, "run": run_id},
            )
        for want_id, kind in searched:
            c.execute(  # each source retires only its own rows
                "UPDATE listings SET active = 0 WHERE want_id = ?1 AND last_run != ?3 AND "
                "CASE WHEN item_id LIKE 'ct%' THEN 'ct' WHEN item_id LIKE 'tcg%' THEN 'tcg' "
                "ELSE kind END = ?2",
                (want_id, kind, run_id),
            )


def retire_unsearched(db: DB, w: dict) -> None:
    """A kind the want no longer searches (raw switched off, say) has no live listings left."""
    kinds = sorted({k for k, _ in match.searches(w)})
    marks = ",".join("?" * len(kinds)) or "''"
    db.run(
        "UPDATE listings SET active = 0 WHERE want_id = ? AND item_id NOT LIKE 'tcg%' AND item_id NOT LIKE 'ct%' "  # nosec B608
        f"AND kind NOT IN ({marks})",
        w["_id"],
        *kinds,
    )
    tcgplayer.retire(db, w)


def photo_check(db: DB, s: Settings, b: Source | None, wants: dict[int, dict], run_id: int) -> None:
    """Check official art for deals, scarce slabs, fair auctions and otherwise eligible low bids."""
    scarce = {r["item_id"] for x in fresh.candidates(db, run_id).values() for r in x}
    scarce |= {r["item_id"] for r in ending.auctions(db, run_id, wants, context(db)[0])}
    extra = scarce | snipes.candidates(db, s, run_id, checked=False).keys()
    rows = db.all(
        "SELECT item_id, kind, want_id, img, art, star, usd, ship, auction, title, changed_photo FROM listings "
        "WHERE active = 1 AND last_run = ? AND item_id NOT LIKE 'ct%' "
        "AND (deal = 1 OR kind = 'psa' AND item_id IN (SELECT value FROM json_each(?))) "
        # The gallery call budget goes to deals and fresh alerts before snipe-only listings.
        "ORDER BY deal DESC, item_id IN (SELECT value FROM json_each(?)) DESC",
        run_id,
        json.dumps(sorted(extra)),
        json.dumps(sorted(scarce)),
    )
    pages = PHOTO_CALLS
    everyone = {x["_id"]: x for x in db.wants(enabled_only=True)}  # siblings outside this sweep too
    todo: dict[int, dict] = {}
    for wid in {r["want_id"] for r in rows}:
        for x in [everyone.get(wid) or wants.get(wid)] + [
            everyone[i] for i in photos.siblings_of(wid, everyone)
        ]:
            if x:
                todo[x["_id"]] = x
    kept = printings.kept(db)  # Luke said what it is: no photo hides it or moves it
    tried: set[str] = set()
    for x in todo.values():
        photos.fetch_prints(x, s.refs_dir, tried)
    for r in rows:
        w = wants.get(r["want_id"])
        old = json.loads(r["art"]) if r["art"] else {}
        if not w or kept.get(r["item_id"]) == r["want_id"]:
            continue
        refs_now = photos.cache_key(s, w, everyone)
        psa = r["kind"] == "psa" and not r["changed_photo"]
        if photos.current(s, w, old, refs_now):
            # Revisit old unclear scans once, without spending another gallery call.
            if not psa or old.get("verdict") != "unclear" or old.get("crop_checked"):
                continue
            res = old
        else:
            res = photos.check(w, r["item_id"], r["img"], s.refs_dir, s.photos_dir)
            shots = [res["photo"]] if res.get("photo") else []
            # A photo already identified as another print stands: in a gallery close-up the drawing
            # it shares with the wanted print can still match, here and for a sibling.
            if res["verdict"] in ("differs", "unclear", "unwanted") and not res.get("print"):
                srcs = []
                if b is not None and pages > 0:
                    pages -= 1
                    srcs = b.item_photos(r["item_id"])[:4]
                complete = bool(srcs)
                for i, src in enumerate(srcs):
                    alt = photos.check(w, f"{r['item_id']}_{i}", src, s.refs_dir, s.photos_dir)
                    complete = complete and alt["verdict"] != "unchecked"
                    if alt.get("photo"):
                        shots.append(alt["photo"])
                    if alt.get("print"):  # this gallery photo is another print: it stands
                        res = alt
                        break
                    if alt["verdict"] == "match":  # a kept art matching beats any other score
                        res = alt
                        break
                    if (alt["score"] or 0) > (res["score"] or 0):
                        res = alt
                # Until one of the listing's own photos was scored, the thumbnail verdict is provisional.
                res["retry"] = not complete and res["verdict"] != "match" and not res.get("print")
            res["refs"] = refs_now
            if res.get("print"):  # only the photo that showed another print says whose print it is
                shots = [res["photo"]]
            if res["verdict"] != "match" and move_to_sibling(
                db, s, r, w, everyone, shots, res.get("print")
            ):
                continue
        if psa and res["verdict"] == "unclear":
            res = photos.recheck_slab(w, s, res)
        db.run(
            "UPDATE listings SET art = ? WHERE item_id = ? AND kind = ?",
            json.dumps(res),
            r["item_id"],
            r["kind"],
        )


MAX_SLAB_READS = 60  # vision calls per sweep; the rest wait for the next one
MAX_LANG_READS = 30  # raw-card language reads per sweep


def _slab_due(r: Any, photo_name: str, want: dict | None = None) -> str:
    """Sort key for a listing whose slab is still to read ('' first), or '~' when it is done.
    Unread first, then failed tries oldest first; an unsure read is read again once its photo changed.
    """
    v = json.loads(r["slab"]) if r["slab"] else None
    if v is None:
        return ""
    if "failed" in v:
        return v["failed"]
    if v.get("grader") == "NONE" and v.get("prompt") != slab.PROMPT_V:
        return "0"  # read before the prompt could say "bare card": read once more
    if slab.unsure(v, want) and v.get("photo") != photo_name:
        return "0"
    return "1" if slab.stale(v, want) else "~"  # read before labels were checked for this


def _primary(item_id: str, photo_name: str) -> bool:
    """Was this the listing's main photo? Gallery photos are saved as <item>_<n>.jpg."""
    return photo_name in ("", f"{item_id}.jpg")


def _block(c: Any, item_id: str, why: str) -> None:
    """Take a listing off for good, or off this want, or off the deals, inside the caller's tx."""
    if slab.for_another(why):
        printings.off_slab(c, item_id)
    elif why == slab.NO_SLAB:  # the slab may be in a photo that was not read
        c.execute("UPDATE listings SET deal = 0 WHERE item_id = ? AND kind = 'psa'", (item_id,))
    else:
        c.execute("INSERT OR REPLACE INTO blocked (item_id, reason) VALUES (?, ?)", (item_id, why))
        c.execute("UPDATE listings SET active = 0, deal = 0 WHERE item_id = ?", (item_id,))


def lang_check(db: DB, s: Settings, run_id: int) -> int:
    """Read the printed language of each raw deal's card; hold one in a language the want is not
    in (a Japanese Envy titled with no language, 2026-11-17). Returns how many were held.

    Each listing is read once per photo; a deal over the per-sweep limit waits, held, for the next
    sweep. A failed read is not held: an LLM outage must not stop alerts.
    """
    if not s.common.llm_url:
        return 0
    llm = LLM(s.common.llm_url, s.common.llm_key, s.common.llm_model, timeout=90)
    rows = db.all(
        "SELECT item_id, kind, want_id, img, art, slab, deal FROM listings WHERE kind = 'raw' "
        "AND active = 1 AND deal = 1 AND last_run = ? AND item_id NOT LIKE 'tcg%' AND item_id NOT LIKE 'ct%'",  # no photo
        run_id,
    )
    langs = {w["_id"]: w.get("lang") for w in db.wants()}

    def done(prev: dict, name: str) -> bool:  # read successfully, of the photo in use now
        return "card_lang" in prev and "card_failed" not in prev and prev.get("photo") == name

    def order(r: Any) -> str:  # read ones first (free), then never tried, then failed oldest first
        prev = json.loads(r["slab"]) if r["slab"] else {}
        name = (json.loads(r["art"]) if r["art"] else {}).get("photo") or ""
        return " " if done(prev, name) else prev.get("card_failed", "")

    dropped = calls = 0
    for r in sorted(rows, key=order):
        art = json.loads(r["art"]) if r["art"] else {}
        prev = json.loads(r["slab"]) if r["slab"] else {}
        name = art.get("photo") or ""
        v = prev  # a confident earlier verdict stands until a new read replaces it
        if done(prev, name):
            pass
        elif calls >= MAX_LANG_READS:
            if not prev:  # never read: no alert until it is; a failed read fails open
                db.run(
                    "UPDATE listings SET deal = 0 WHERE item_id = ? AND kind = 'raw'", r["item_id"]
                )
                continue
        else:
            photo = s.photos_dir / name if name else None
            if not (photo and photo.exists()):
                photo = photos.download(
                    photos.upgrade(r["img"]), s.photos_dir / f"{r['item_id']}.jpg"
                )
            calls += 1
            got = slab.read_card_lang(llm, db, photo) if photo else None
            if got is None:  # retried next sweep, after listings never tried
                now = dt.datetime.now().isoformat(timespec="seconds")
                v = {**prev, "card_failed": now, "photo": name}
            elif got["sure"] and got["card_lang"] not in ("NONE", "OTHER"):
                v = {**got, "photo": name}
            elif (
                prev.get("sure") and "card_lang" in prev
            ):  # inconclusive: the earlier verdict stands
                v = {**prev, "photo": name}
            else:
                v = {**got, "photo": name}
            db.run(
                "UPDATE listings SET slab = ? WHERE item_id = ? AND kind = 'raw'",
                json.dumps(v),
                r["item_id"],
            )
        why = slab.card_wrong(v, langs.get(r["want_id"]))
        if why:  # held, not blocked: a want in the card's own language may still take it
            db.run("UPDATE listings SET deal = 0 WHERE item_id = ? AND kind = 'raw'", r["item_id"])
            dropped += 1
            log.info("listing %s dropped: %s", r["item_id"], why)
    return dropped


def slab_check(db: DB, s: Settings, run_id: int) -> int:
    """Read the slab label of each live PSA 10 listing; drop one that is another grader's slab
    (a CGC 9 titled "PSA 10"), a lower PSA grade, or a label naming a language the want is not
    in (a "JP" label on an English want). Returns how many were dropped.

    A deal whose slab could not be read this sweep (over the limit) is held out of this sweep's
    alerts and rated again next sweep. A failed read is not held: an LLM outage must not stop alerts.
    """
    if not s.common.llm_url:
        return 0
    llm = LLM(s.common.llm_url, s.common.llm_key, s.common.llm_model, timeout=90)
    rows = db.all(
        "SELECT item_id, kind, want_id, img, art, slab, deal, star FROM listings "
        "WHERE kind = 'psa' AND active = 1 AND item_id NOT LIKE 'ct%' "
        "AND last_run = ?",
        run_id,
    )
    langs = {w["_id"]: w for w in db.wants()}  # each want: its language and foil rule
    due = []
    dropped = 0
    for r in rows:
        art = json.loads(r["art"]) if r["art"] else {}
        key = _slab_due(r, art.get("photo") or "", langs.get(r["want_id"]))
        if key != "~":
            prev = json.loads(r["slab"]) if r["slab"] else {}
            if slab.bare(prev, langs.get(r["want_id"])):
                with db.tx() as c:  # a known bare card stays held until a new read clears it
                    _block(c, r["item_id"], slab.NO_SLAB)
            due.append((0 if r["deal"] else 1, key, r, art))
            continue
        # A read kept from an earlier sweep still faces today's rules (a cached NONE, say).
        cached = json.loads(r["slab"])
        why = slab.wrong(cached, langs.get(r["want_id"]), r["star"])
        if not why and cached.get("hold"):
            why = slab.NO_SLAB  # seen bare before, and no PSA slab read since
        on_main = cached.get("main") or _primary(r["item_id"], cached.get("photo") or "")
        if why == slab.NO_SLAB and not on_main:  # a bare gallery scan: read again, main photo too
            with db.tx() as c:  # held meanwhile
                _block(c, r["item_id"], slab.NO_SLAB)
            due.append((0 if r["deal"] else 1, "0", r, art))
            continue
        if why:
            with db.tx() as c:
                _block(c, r["item_id"], why)
            dropped += 1
            log.info("listing %s dropped: %s", r["item_id"], why)
    due.sort(key=lambda x: (x[0], x[1]))
    calls = 0  # model calls this sweep: a main-photo fallback counts as one too
    for _, _, r, art in due:
        lang = langs.get(r["want_id"])
        if calls >= MAX_SLAB_READS:
            prev = json.loads(r["slab"]) if r["slab"] else {}
            unfinished = prev.get("pending") or slab.bare(prev, lang) or slab.stale(prev, lang)
            if r["deal"] and (not r["slab"] or unfinished):  # unread or unfinished: no alert yet
                db.run(
                    "UPDATE listings SET deal = 0 WHERE item_id = ? AND kind = ?",
                    r["item_id"],
                    r["kind"],
                )
            continue
        prev = json.loads(r["slab"]) if r["slab"] else {}
        pending = bool(prev.get("pending"))  # owes a read of the main photo: go straight to it
        bare = slab.bare(prev, lang)  # seen as a bare card, with no PSA slab read since
        main_path = s.photos_dir / f"{r['item_id']}.jpg"
        photo = s.photos_dir / art["photo"] if art.get("photo") and not pending else None
        if not (photo and photo.exists()):
            photo = photos.download(photos.upgrade(r["img"]), main_path)
        calls += 1
        v = slab.read(llm, db, photo) if photo else None
        need_main = False
        if v is not None:
            v.update(photo=art.get("photo") or "", prompt=slab.PROMPT_V, main=photo == main_path)
            if slab.wrong(v, lang) == slab.NO_SLAB:
                bare = True
                if not v["main"]:  # a gallery scan of the bare card: the main photo decides
                    need_main = True
                    again = None
                    if calls < MAX_SLAB_READS:
                        calls += 1
                        main = photos.download(photos.upgrade(r["img"]), main_path)
                        again = slab.read(llm, db, main) if main else None
                    v = None
                    if again is not None:  # keyed to the same photo choice: not read again
                        v = {**again, "photo": art.get("photo") or "", "main": True}
                        v["prompt"] = slab.PROMPT_V
        if v is None:  # retried next sweep like any failed read
            v = {"failed": dt.datetime.now().isoformat(timespec="seconds")}
            if pending or need_main:
                v["pending"] = True
        confirmed = v.get("grader") == "PSA" and bool(v.get("sure"))
        why = slab.wrong(v, lang, r["star"]) if "failed" not in v else ""
        if bare and not confirmed:
            v["hold"] = True  # only a confident PSA read clears a card seen bare
            why = why or slab.NO_SLAB
        elif v.get("pending"):
            why = slab.NO_SLAB  # held until its main photo is read
        with db.tx() as c:  # the read and the rejection together: a cached CGC read always drops
            c.execute(
                "UPDATE listings SET slab = ? WHERE item_id = ? AND kind = ?",
                (json.dumps(v), r["item_id"], r["kind"]),
            )
            if why:
                _block(c, r["item_id"], why)
            elif bare and confirmed and r["deal"]:  # the PSA slab read lifts the hold
                c.execute(
                    "UPDATE listings SET deal = 1 WHERE item_id = ? AND kind = ?",
                    (r["item_id"], r["kind"]),
                )
        if why:
            dropped += 1
            log.info("listing %s dropped: %s", r["item_id"], why)
    return dropped


def move_to_sibling(
    db: DB,
    s: Settings,
    r: Any,
    w: dict,
    wants: dict[int, dict],
    shots: list[str],
    seen: str | None = None,
) -> bool:
    """A photo that is another print of the same card moves the listing to that print's want."""
    family = match.comp_id(w)
    sibs = [
        x
        for x in wants.values()
        if x["_id"] != w["_id"]
        and match.comp_id(x) == family
        and (not seen or photos.wants_print(x, seen, s.refs_dir))  # the print the photo showed
        and r["kind"] in {k for k, _ in match.searches(x)}  # never into a print with raw off
        and match.keep(x, r["kind"], r["title"], r["title"])  # star tier and number must agree
    ]
    if not sibs or not w.get("family") and not any(x.get("family") for x in sibs):
        return False
    for sib in sibs:
        # every photo already downloaded for this listing; "file:" means use the cached copy
        got = next(
            (
                g
                for g in (
                    photos.check(sib, shot.rsplit(".", 1)[0], "file:", s.refs_dir, s.photos_dir)
                    for shot in shots
                )
                if g["verdict"] == "match"
            ),
            None,
        )
        if got is None:
            continue
        got["refs"] = photos.cache_key(s, sib, wants)  # the key photo_check compares next sweep
        cap = match.ceiling(sib, r["kind"], r["star"], db.defaults())
        db.run(
            "UPDATE listings SET want_id = ?, cap = ?, deal = ?, art = ? WHERE item_id = ? AND kind = ?",
            sib["_id"],
            cap,
            value.wanted({**dict(r), "cap": cap}, value.under(sib)),
            json.dumps(got),
            r["item_id"],
            r["kind"],
        )
        return True
    return False


def rate(db: DB, s: Settings, run_id: int, wants: dict[int, dict]) -> int:
    """Drop deals the sold comps say are fair or high; returns how many were dropped."""
    rows = [
        dict(r)
        for r in db.all(
            "SELECT * FROM listings WHERE last_run = ? AND deal = 1 AND item_id NOT IN "
            "(SELECT item_id FROM outcomes WHERE status IN ('sold', 'unsold'))",  # over: keep as it was
            run_id,
        )
    ]
    if not rows:
        return 0
    cmp, pop = context(db)
    drop = []
    for r in rows:
        w = wants.get(r["want_id"])
        if w and not verdict_for(db, s, r, w, cmp, pop).is_deal:
            drop.append((r["item_id"], r["kind"]))
    with db.tx() as c:
        c.executemany("UPDATE listings SET deal = 0 WHERE item_id = ? AND kind = ?", drop)
    return len(drop)


def context(db: DB) -> tuple[dict, list[dict]]:
    sold = [dict(r) for r in db.all("SELECT * FROM sold")]
    pop = [dict(r) for r in db.all("SELECT * FROM pop")]
    return value.comps(sold, dt.date.today()), pop


def verdict_for(db: DB, s: Settings, listing: dict, w: dict, cmp: dict, pop: list[dict]):
    return value.assess(
        listing,
        w,
        cmp,
        value.pop_for(pop, w),
        db.gem_rates(),
        s.grading_fee,
        s.grading_ship,
    )


def alert(db: DB, s: Settings, run_id: int, wants: dict[int, dict]) -> tuple[int, str]:
    """Alert each deal and scarce PSA 10 once, and again 10% cheaper or once a deal: (count, status)."""
    scarce = fresh.scarce(db, s, run_id)
    rows = [
        dict(r)
        for r in db.all(
            """SELECT l.*, a.usd AS alerted_usd, a.deal AS was_deal FROM feed_listings l
               LEFT JOIN alerts a ON a.item_id = l.item_id AND a.kind = l.kind
               WHERE l.active = 1 AND l.last_run = ?
                 AND (l.deal = 1 OR l.kind = 'psa' AND l.item_id IN (SELECT value FROM json_each(?)))""",
            run_id,
            json.dumps(sorted(scarce)),
        )
    ]
    news = []
    for r in rows:
        w = wants.get(r["want_id"])
        if not w or not fresh.due(r, w, r["alerted_usd"], r["was_deal"]):
            continue
        if not w.get("_enabled", True) and not fresh.can_retry(db, r):
            continue
        if (json.loads(r["art"]) if r["art"] else {}).get("verdict") != "differs":
            news.append((r, w))
    if not news:
        return 0, "nothing new"
    cmp, pop = context(db)
    scored = []
    for r, w in news:
        v = verdict_for(db, s, r, w, cmp, pop)  # with a why: an alert of its own, before the rest
        r["why"] = f"under ${value.under(w):g}" if v.bargain else scarce.get(r["item_id"], "")
        scored.append((r, v))
    order = {"great": 0, "good": 1, "unknown": 2, "fair": 3, "high": 4}
    scored.sort(key=lambda x: (not x[0]["why"], order.get(x[1].alert_rating, 5), x[1].total))
    alone = max(s.alert_individual, sum(bool(r["why"]) for r, _ in scored))
    results, sent = [], 0
    for r, v in scored[:alone]:
        art = json.loads(r["art"]) if r["art"] else {}
        tag = {"match": "art ✓", "unclear": "art ?"}.get(art.get("verdict", ""), "")
        drop = " (price drop)" if value.landed(r) < (r["alerted_usd"] or 0) else ""
        warn = match.caution(wants.get(r["want_id"]) or {}, r["kind"])
        facts = [
            warn and f"⚠ Fake risk: {warn}",
            v.advice,
            r["time_left"] and f"auction {r['bids']} {r['time_left']}",
            tag,
        ]
        title, body, button = notify.compose(
            (r["why"] or v.rating).upper(), f"{v.headline}{drop}", [x for x in facts if x], "deal"
        )
        # A price drop replaces the phone's earlier alert about the same listing.
        key = f"{r['item_id']}/{r['kind']}"
        res = _tell(db, s, (title, body, button), f"/deal/{key}", f"deals/{key}", collapse=key)
        results.append(res)
        if not wants[r["want_id"]].get("_enabled", True) and v.bargain:
            fresh.delivered(db, r, res)
        if res == "sent":
            sent += 1
            _mark(db, [r], run_id)
    rest = scored[alone:]
    if rest:
        # one deal a line, not compose's one line of facts: up to 15 of them are read as a list
        lines = "\n".join(f"{v.rating}: {v.headline}" for _, v in rest[:15])
        title, _, button = notify.compose("Card deals", f"{len(rest)} more", [], "all deals")
        res = _tell(db, s, (title, lines, button), f"/run/{run_id}", "deals")
        results.append(res)
        if res == "sent":
            sent += len(rest)
            _mark(db, [r for r, _ in rest], run_id)
    return sent, ", ".join(sorted(set(results)))


def alert_ending(db: DB, s: Settings, run_id: int, wants: dict[int, dict], status: str) -> str:
    """One quiet alert for each auction at a fair price that ends soon, once; the sweep's alert
    status with theirs added. They are no deals, so they are not counted as such."""
    results = []
    for r in ending.auctions(db, run_id, wants, context(db)[0]):
        w = wants[r["want_id"]]
        if not (fresh.photo_ok(r, printings.kept(db)) and fresh.label_ok(r, w, s)):
            continue
        key = f"{r['item_id']}/{r['kind']}"
        told, quiet = ending.words(r, w), notify.QUIET
        res = _tell(db, s, told, f"/deal/{key}", f"deals/{key}", collapse=key, priority=quiet)
        results.append(res)
        if res == "sent":
            _mark(db, [r], run_id, deal=False)
    if not results:
        return status
    return ", ".join(sorted(set(results + ([] if status == "nothing new" else [status]))))


def _tell(db: DB, s: Settings, words: tuple[str, str, str], path: str, opens: str, **more) -> str:
    """One alert (title, body, button) to the channels and the phone, kept in the history."""
    c = s.common
    return notify.send(
        c.apprise_urls,
        words[0],
        words[1],
        c.link(path),
        words[2],
        db=db,
        common=c,
        open=opens,
        **more,
    )


def baseline(db: DB, s: Settings, run_id: int, deals: int) -> tuple[int, str]:
    """First alerting sweep: one summary alert; today's deals join the ledger only once it is sent."""
    fact = "From now on each new deal gets its own alert."
    words = notify.compose("sleeper is watching", f"{deals} deals live now", [fact], "deals")
    res = _tell(db, s, words, f"/run/{run_id}", "deals")
    if res == "sent":
        told = [
            dict(r)
            for r in db.all(
                "SELECT item_id, kind, usd, ship, art, deal FROM feed_listings WHERE last_run = ? AND deal = 1",
                run_id,
            )
            # A provisional photo mismatch stays out of the ledger so a later match can alert.
            if (json.loads(r["art"]) if r["art"] else {}).get("verdict") != "differs"
        ]
        _mark(db, told, run_id, first=True)
    return 0, f"baseline {res}"


def _mark(db: DB, rows: list[dict], run_id: int, *, deal: bool = True, first: bool = False) -> None:
    """The listings one sent alert told of, all or none of them. ``run_alerts`` is what the sweep's
    page and the summary list as deals. ``first``: the alert was the first sweep's summary."""
    with db.tx() as c:
        c.executemany(
            "INSERT INTO alerts (item_id, kind, usd, run_id, deal) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(item_id, kind) DO UPDATE SET usd = excluded.usd, run_id = excluded.run_id, "
            "deal = excluded.deal, sent = datetime('now')",
            [(r["item_id"], r["kind"], value.landed(r), run_id, r["deal"]) for r in rows],
        )
        if deal:
            c.executemany(
                "INSERT OR IGNORE INTO run_alerts (run_id, item_id, kind) VALUES (?, ?, ?)",
                [(run_id, r["item_id"], r["kind"]) for r in rows],
            )
        if first:  # not db.put: its own connection would wait for this one
            c.execute("INSERT OR REPLACE INTO kv (key, value) VALUES ('baseline_done', 'true')")


def load_export(db: DB, body: dict) -> dict:
    """Load {wants, defaults, gem_rates, ref_labels, block, pop, sold}; wants match on set and name."""
    added = updated = 0
    existing = {(w.get("set"), w["who"]): w for w in db.wants()}
    for w in body.get("wants", []):
        old = existing.get((w.get("set"), w["who"]))
        if old:  # watched or paused, and until when, stays as Luke left it
            w = {k: v for k, v in (w | {"resume": old.get("resume")}).items() if v or k != "resume"}
        want_id = db.save_want(w, old["_id"] if old else None, enabled=not old or old["_enabled"])
        db.run("UPDATE listings SET art = NULL WHERE want_id = ?", want_id)
        updated += bool(old)
        added += not old
    if isinstance(body.get("ref_labels"), dict):  # {image stem: printed rarity, e.g. "SR★★"}
        db.put("ref_labels", {**db.get("ref_labels", {}), **body["ref_labels"]})
    for setting in ("defaults", "gem_rates"):
        if setting in body:
            db.put(setting, body[setting])
    for item, why in (body.get("block") or {}).items():
        db.run("INSERT OR REPLACE INTO blocked (item_id, reason) VALUES (?, ?)", item, why)
    pop = body.get("pop") or {}
    if pop.get("rows"):
        with db.tx() as c:
            c.execute("DELETE FROM pop")
            c.executemany(
                "INSERT INTO pop (set_name, term, descr, gems, total, fetched) VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (
                        p["set"],
                        p.get("term"),
                        p["desc"],
                        p["gems"],
                        p["total"],
                        pop.get("fetched", ""),
                    )
                    for p in pop["rows"]
                ],
            )
    sold = import_sold(db, body["sold"]) if body.get("sold") else 0
    return {"added": added, "updated": updated, "pop": len(pop.get("rows", [])), "sold": sold}


def import_sold(db: DB, sold: dict) -> int:
    """Sales from a signed-in browser: {item_id: {set, who, kind, star, usd, date, title}}."""
    wants = {}
    for w in db.wants():  # a split print is pushed under its card's name; comps go to the family
        wants[(w.get("set"), w["who"])] = w
        if w.get("family") and w.get("match"):
            wants.setdefault((w.get("set"), w["match"]), w)
    rows = []
    for raw_id, x in sold.items():
        item_id = match.ebay_id(raw_id)
        want = wants.get((x.get("set"), x.get("who")))
        if x.get("star") is None:  # sold.star is required, but other sales can still be imported
            continue
        if item_id and want and x.get("usd") and not match.wrong_finish(want, x["title"]):
            star = match.sale_bucket(want, str(x["star"]))
            sale = (x["kind"], star, float(x["usd"]), x["date"], x["title"][:200])
            rows.append((item_id, match.comp_id(want), *sale))
    with db.tx() as c:
        before = c.total_changes
        c.executemany(
            "INSERT OR IGNORE INTO sold (item_id, want_id, kind, star, usd, date, title) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        return c.total_changes - before


def default_source(s: Settings) -> Source:
    """The Browse API when a keyset is configured, otherwise headless Chromium."""
    if s.ebay_api:
        return BrowseAPI(s.ebay_client_id, s.ebay_client_secret)
    return Browser(headless=s.headless, tries=s.fetch_tries)


def run(
    db: DB,
    s: Settings,
    trigger: str = "schedule",
    only: str = "",
    notify_on: bool = True,
    want_ids: list[int] | None = None,
    browser: Callable[[], Source] | None = None,
    progress: Callable[[str], None] | None = None,
) -> int:
    """Run one sweep; returns the run id. Refuses (returns False) while another sweep is running.

    The lock is a file beside the database, so it also stops a CLI sweep overlapping the server's;
    holding it marks a sweep that a restart cut off as interrupted."""
    with runs.only(db) as mine:
        if not mine:
            return False
        return _sweep(db, s, trigger, only, notify_on, want_ids, browser, progress)


def _sweep(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: DB,
    s: Settings,
    trigger: str,
    only: str,
    notify_on: bool,
    want_ids: list[int] | None,
    browser: Callable[[], Source] | None,
    progress: Callable[[str], None] | None,
) -> int:
    run_id, began = 0, time.monotonic()
    say = progress or (lambda m: log.info("%s", m))
    try:
        if (only or want_ids) and trigger not in health.PART:  # subset with a default trigger
            trigger = "some cards"
        run_id = runs.start(db, trigger)
        wants = db.watched()
        if want_ids:  # the look between sweeps found a bargain of a paused want
            wants += db.asleep()
        else:  # no search retires such a bargain: it is live until the next full sweep
            db.run(RETIRE_PAUSED)
        wants = health.longest_waiting(db, wants)
        if only:
            subs = [o.strip().lower() for o in only.split(",") if o.strip()]
            wants = [w for w in wants if any(o in w["who"].lower() for o in subs)]
        if want_ids:
            wants = [w for w in wants if w["_id"] in want_ids]
        by_id = {w["_id"]: w for w in wants}
        defaults, gone, wrong = db.defaults(), db.blocked(), printings.wrong(db, s)
        today = dt.date.today().isoformat()
        found, sold, searched, failed = [], [], [], []
        n, answered = 0, False
        say(f"source: {'eBay Browse API' if s.ebay_api and not browser else 'browser'}")
        cache: dict = {}
        with (browser or (lambda: default_source(s)))() as b:
            for i, w in enumerate(wants, 1):
                blocked = gone | wrong.get(w["_id"], set())
                f, so, ok, bad = collect(b, w, blocked, defaults, today, s.ebay_sold, cache)
                if not w["_enabled"]:  # paused: its bargains and nothing else
                    f = [x for x in f if value.bargain(x, value.under(w))]
                rows_for = {k: cache.get(match.live_url(k, q)) for k, q in match.searches(w)}
                complete = {k: rows for k, rows in rows_for.items() if k not in bad}
                health.record(db, run_id, w["_id"], health.tally(w, complete, blocked))
                answered |= any(v is not None for v in rows_for.values())  # eBay's, not TCGplayer's
                n += len(ok) + len(bad)
                found += f
                sold += so
                wide = {k for k, got in rows_for.items() if got and got.cut}  # these retire nothing
                searched += [(w["_id"], k) for k in ok if k not in wide]
                failed += [f"{w['who']} ({k})" for k in bad]
                say(f"[{i}/{len(wants)}] {w['who']}: {len(f)} listings, {len(so)} sold")
            ct = [] if trigger == fresh.TRIGGER else [w for w in wants if w["_enabled"]]
            offers, ct_reads = cardtrader_listings(db, s, ct, defaults)
            found += offers
            for x in (found, sold):  # a tie between two prints goes to the first
                x.sort(key=lambda f: f["want_id"])
            on = db.still_on(by_id)  # one paused or bought during the searches does not come back
            uniq = assign(db, [f for f in found if f["want_id"] in on], by_id)
            store(db, run_id, list(uniq.values()), sold, searched + ct_reads)
            for w in wants:
                retire_unsearched(db, w)
            health.prune(db, run_id)
            if trigger != fresh.TRIGGER:  # up to 200 calls, too many for a look at one new slab
                got = outcomes.check(db, b)  # sales join the comps before this sweep rates anything
                say(f"outcomes: {got['asked']} checked, {got['sold']} sold, {got['unsold']} unsold")
            demoted = rate(db, s, run_id, by_id)
            say(f"price check: {demoted} under the ceiling but not below recent sales")
            say(
                f"photo check: {printings.check(db, s, deals=True, selected=by_id)} are another printing"
            )
            photo_check(db, s, b, by_id, run_id)
            # a deal can move to a sibling print outside a filtered sweep: rate and alert it too
            by_id = {x["_id"]: x for x in db.wants(enabled_only=True)} | by_id
            rate(db, s, run_id, by_id)  # a listing moved to a sibling print is rated as that print
            db.run(  # a photo of art Luke has unticked on the want is not a deal either
                "UPDATE listings SET deal = 0 WHERE last_run = ? AND deal = 1 "
                "AND json_extract(art, '$.verdict') = 'unwanted'",
                run_id,
            )
            say(f"slab check: {slab_check(db, s, run_id)} not a PSA 10 slab")
            say(f"language check: {lang_check(db, s, run_id)} raw cards in another language")
        if tracking := snipes.tracking(db, s):  # Recover bids even if eBay is down.
            snipes.update(db, s, run_id)
        by_id = db.still_on(by_id)  # nor is one stopped since then told of
        row = db.one("SELECT count(*) AS n FROM feed_listings WHERE last_run = ? AND deal", run_id)
        deals = row["n"] if row else 0
        first = not db.get("baseline_done", False) and not only and not want_ids
        if not answered:
            sent, status = 0, "nothing searched"
        elif notify_on and first:
            sent, status = baseline(db, s, run_id, deals)
        elif notify_on:
            sent, status = alert(db, s, run_id, by_id)
            status = alert_ending(db, s, run_id, by_id, status)
        else:
            sent, status = 0, "off for this run"
        if tracking and notify_on:
            status = snipes.alerts(db, s, run_id if answered and not first else None, status)
        why = getattr(b, "why", "")  # set when eBay cut the sweep off
        cut = health.cut_short(why, n, len(failed), len(uniq)) if answered and why else ""
        # The sweep's own counts first: a crash before finish then reads as interrupted.
        db.run(
            "UPDATE runs SET searches = ?, failed = ?, deals = ?, new_deals = ? WHERE id = ?",
            *(n, json.dumps(failed), deals, sent, run_id),
        )
        down = "" if answered else why or ("every search failed" if n else "nothing searched")
        health.ebay_read(db, run_id, uniq, failed, down, bool(cut), time.monotonic() - began)
        if answered:
            health.other_reads(db, run_id, uniq, searched, failed)
        full = not only and not want_ids
        runs.finish(
            db,
            run_id,
            status="partial" if cut else "success" if answered else "failed",
            alerts=status,
            error=cut or None,
            common=s.common if full and notify_on else None,
            noun="sweep" if full and not cut else "part sweep",  # only a whole one clears the mark
            **health.ALERTS,
        )
        if not answered:  # only now: a failed run that read something alerts twice for eBay
            health.other_reads(db, run_id, uniq, searched, failed)
        if full and answered:
            health.tell_cut(db, s, cut, notify_on)
        say(f"done: {len(uniq)} listings, {deals} deals, {sent} alerted ({status})")
        say(f"photos kept: {pictures.keep(db, s.img_dir)}")  # last: it never holds an alert
        say(f"printing check: {printings.check(db, s, deals=False)} more are another printing")
    except Exception as e:
        log.error("Sweep %s failed (%s)", run_id, type(e).__name__)
        # Says why at once, before the ledger is touched: a full disk must not silence it. The
        # cluster's alert on the last success is the net under it.
        if notify_on:
            notify.crashed(db, s.common, e, noun="sweep", open="runs")
        if not run_id:
            raise
        runs.finish(db, run_id, status="failed", error=f"{type(e).__name__} (run {run_id})")
    return run_id
