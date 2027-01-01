"""Which wants can never match, and why the results of a search were dropped.

The settings of a want can rule out every listing while its page shows a plain "0 live", which reads as nothing
for sale. Each sweep records, per want and search, how many rows eBay returned, how many the want kept and
why the rest were dropped; a want that keeps nothing sweep after sweep, mostly for a missing required word,
is flagged on the ops page.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Protocol

from fieldkit import health, notify, runs, scheduler

from . import fresh, match, photos, printings, tcgplayer
from .config import Settings
from .db import DB
from .ebay_api import BrowseAPI

# Whether each marketplace still works: the alert, the Runs pages, the phone and the metrics.
SOURCES = health.Watch(items=runs.ITEMS)
ALERTS: dict[str, Any] = {"open": "runs", "sources": SOURCES}  # for a sweep's runs.finish
SWEEPS = 3  # sweeps in a row that must keep nothing before a want is flagged
KEEP_RUNS = 30  # tallies older than this many runs are deleted


class Searcher(Protocol):  # pylint: disable=too-few-public-methods
    def search(self, url: str) -> list[dict] | None: ...


# The summary, phone and cluster agree on which sweeps cover the whole watchlist.
PART = (fresh.TRIGGER, "one card", "some cards")
DELIVERED = (
    f"status = 'success' AND searches > 0 AND trigger NOT IN {PART} "
    "AND alerts NOT LIKE 'failed%' AND alerts NOT LIKE '%failed:%'"
)


CUT_TOLD = "cut_sweep_told"  # kv: the alert for a sweep cut short went out, none has worked since


def cut_short(why: str, searches: int, failed: int, listings: int) -> str:
    """What a sweep that eBay cut off still did."""
    return (
        f"Stopped early: {why}. {searches - failed:,} of {searches:,} searches done, "
        f"{listings:,} listing{'' if listings == 1 else 's'} checked."
    )


def ebay_read(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: DB,
    run_id: int,
    items: Iterable[tuple[str, str]],
    failed: list[str],
    down: str,
    cut: bool,
    seconds: float,
) -> None:
    """Record eBay as a source of a sweep; ``down`` says why it answered nothing, "" if it did."""
    if down:
        runs.source(db, run_id, "eBay", error=down, seconds=seconds)
        return
    count = sum(not i.startswith((tcgplayer.PREFIX, "ct")) for i, _ in items)
    lost = any(not x.endswith(f"({tcgplayer.PREFIX})") for x in failed)
    runs.source(db, run_id, "eBay", count, partial=lost or cut, seconds=seconds)


def other_reads(
    db: DB,
    run_id: int,
    items: Iterable[tuple[str, str]],
    searched: list[tuple[int, str]],
    failed: list[str],
) -> None:
    """Count other marketplaces separately. The daily report tracks CardTrader API failures."""
    offers = sum(i.startswith("ct") for i, _ in items)
    if offers:
        runs.source(db, run_id, "CardTrader", offers)
    lost = any(x.endswith(f"({tcgplayer.PREFIX})") for x in failed)
    read = any(kind == tcgplayer.PREFIX for _, kind in searched)
    if read:
        count = sum(i.startswith(tcgplayer.PREFIX) for i, _ in items)
        runs.source(db, run_id, "TCGplayer", count, partial=lost)
    elif lost:
        runs.source(db, run_id, "TCGplayer", error="every read failed")
    if read or offers:
        db.run(  # the total, for a run that was closed before this
            "UPDATE runs SET listings = "
            "(SELECT sum(count) FROM run_sources WHERE run_id = runs.id) WHERE id = ?",
            run_id,
        )


def note(s: Settings, run: Any) -> str:
    """What to say of a sweep cut short, with when the next one starts; "" for any other."""
    if not run or run["status"] != "partial":
        return ""
    return f"{run['error']} {next_sweep(s)}"


def next_sweep(s: Settings) -> str:
    """All the home page adds for a sweep cut short: its status line says why."""
    return f"Next sweep {scheduler.next_time(s.schedule, s.common.timezone):%H:%M}."


def tell_cut(db: DB, s: Settings, cut: str, notify_on: bool) -> None:
    """The quiet alert for a full sweep that was cut short, once until one gets to its end
    (``cut`` empty). An alert that did not leave is tried again at the next."""
    told = db.get(CUT_TOLD, False)
    if cut and notify_on and not told:
        told = (
            notify.send(
                s.common.apprise_urls,
                "Problem: the sweep stopped early",
                f"{cut.removeprefix('Stopped early: ')} {next_sweep(s)} "
                "No more alerts about this until a sweep gets to its end.",
                s.common.link("/runs"),
                "Open the runs",
                notify.QUIET,
                db=db,
                common=s.common,
                open="runs",
                collapse="sweep-failed",
            )
            == "sent"
        )
    db.put(CUT_TOLD, bool(cut and told))


def longest_waiting(db: DB, wants: list[dict]) -> list[dict]:
    """The wants in the order to search them: first those eBay answered for longest ago, so a
    sweep that is cut off does not miss the same cards as the last one."""
    last = {
        (r["want_id"], r["kind"]): r["run"]
        for r in db.all(
            "SELECT want_id, kind, max(run_id) AS run FROM want_runs GROUP BY want_id, kind"
        )
    }

    def oldest(w: dict) -> int:  # graded may have worked and raw not, or never
        return min((last.get((w["_id"], kind), 0) for kind, _ in match.searches(w)), default=0)

    return sorted(wants, key=oldest)


def drop_reason(w: dict, kind: str, r: dict) -> str | None:
    """Why the sweep would not keep this row for the want, or None when it would."""
    why = match.why_dropped(w, kind, r["title"], r["text"])
    if why is None and match.money(r.get("price") or "") <= 0:
        return "price"
    return why


def tally(w: dict, rows_for: dict[str, list[dict] | None], blocked: set[str]) -> list[dict]:
    """Per search the want ran: rows returned, rows kept, drop reasons, and whether the list was cut.
    ``rows_for`` maps a kind to the rows its search returned (None when the search failed, which is
    left out)."""
    out = []
    for kind, rows in rows_for.items():
        if rows is None:
            continue
        reasons: Counter[str] = Counter()
        kept = 0
        for r in rows:
            if r["id"] in blocked:
                reasons["blocked"] += 1
                continue
            why = drop_reason(w, kind, r)
            if why is None:
                kept += 1
            else:
                reasons[why] += 1
        out.append({"kind": kind, "returned": len(rows), "kept": kept, "reasons": dict(reasons)})
        if getattr(rows, "cut", False):
            out[-1]["cut"] = True
    return out


def record(db: DB, run_id: int, want_id: int, tallies: list[dict]) -> None:
    for t in tallies:
        db.run(
            "INSERT OR REPLACE INTO want_runs (run_id, want_id, kind, returned, kept, reasons, cut) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            run_id,
            want_id,
            t["kind"],
            t["returned"],
            t["kept"],
            json.dumps(t["reasons"]),
            int(t.get("cut", False)),
        )


def prune(db: DB, run_id: int) -> None:
    db.run(  # each search keeps its newest row: longest_waiting reads it
        "DELETE FROM want_runs WHERE run_id <= ? AND (want_id, kind, run_id) NOT IN "
        "(SELECT want_id, kind, max(run_id) FROM want_runs GROUP BY want_id, kind)",
        run_id - KEEP_RUNS,
    )


def never_matches(db: DB) -> list[dict[str, Any]]:
    """Enabled wants whose search returned rows but kept none in each of the last SWEEPS sweeps that
    ran it, with a missing required word ("words") behind at least half the drops: the signature of
    settings no seller's title can meet, not of a market with nothing for sale."""
    wants = {w["_id"]: w for w in db.wants(enabled_only=True)}
    rows = db.all("SELECT * FROM want_runs ORDER BY run_id DESC")
    recent: dict[tuple[int, str], list[Any]] = {}
    for r in rows:
        key = (r["want_id"], r["kind"])
        if r["want_id"] in wants and len(recent.setdefault(key, [])) < SWEEPS:
            recent[key].append(r)
    out = []
    for (wid, kind), rs in recent.items():
        if kind not in {k for k, _ in match.searches(wants[wid])}:
            continue  # a search the want no longer runs (its raw query was removed)
        if len(rs) < SWEEPS or any(r["kept"] or not r["returned"] for r in rs):
            continue
        reasons: Counter[str] = Counter()
        for r in rs:
            reasons.update(json.loads(r["reasons"]))
        dropped = sum(reasons.values())
        if dropped and reasons["words"] * 2 >= dropped:
            w = wants[wid]
            words = w.get("match") or " or ".join(
                match.magic_short(name) for name in w.get("magic_names", [])
            )
            if not words and "q" not in w:
                words = w["who"]
            out.append(
                {
                    "want_id": wid,
                    "who": w["who"],
                    "kind": kind,
                    "returned": rs[0]["returned"],
                    "words": words,
                    "reasons": dict(reasons.most_common()),
                }
            )
    return sorted(out, key=lambda x: (x["who"], x["kind"]))


def too_wide(db: DB) -> list[dict[str, Any]]:
    """Searches of enabled wants whose last answer was cut at the row limit: the listings past it are
    not seen, and none is retired (sweep.py)."""
    wants = {w["_id"]: w for w in db.wants(enabled_only=True)}
    rows = db.all(  # with max(), SQLite takes the other columns from that newest row
        "SELECT want_id, kind, returned, cut, max(run_id) FROM want_runs GROUP BY want_id, kind"
    )
    return sorted(
        (
            {
                "want_id": r["want_id"],
                "who": wants[r["want_id"]]["who"],
                "kind": r["kind"],
                "returned": r["returned"],
            }
            for r in rows
            if r["cut"]
            and r["want_id"] in wants
            and r["kind"] in {k for k, _ in match.searches(wants[r["want_id"]])}
        ),
        key=lambda x: (x["who"], x["kind"]),
    )


RAW_OFF_NOTE = "This card is graded only: its search for raw copies does not run."


def duplicates(db: DB, refs_dir: Path) -> list[dict[str, Any]]:
    """Catalogued prints that more than one enabled want of a language would take with the same kind
    of search, judged by photos.wants_print() as the photo check judges them. The sweep gives each
    listing to one of them, so the other shows nothing for it and its searches are spent twice.
    Usually a want split out of a family whose old copy is still on. Wants whose art names no known
    print are left out: the photo check, not their card list, decides what they take."""
    catalogue = sorted(
        {f.stem for f in (refs_dir / photos.PRINTS).glob("*") if f.suffix in (".png", ".jpg")}
    )
    takers: dict[tuple[str, str, str], dict[int, str]] = {}
    for w in db.wants(enabled_only=True):
        stems = [r.stem for r in photos.refs_for(w, refs_dir)] + [
            Path(x).stem for x in w.get("refs") or []
        ]
        if any(not photos.prints_in(x) for x in stems):
            continue
        # its card numbers, listed or in its art: a print of any of them may be one it takes
        nums = match.card_numbers(" ".join([str(w.get("cards") or "")] + stems))
        nums |= {c.rsplit("-", 1)[-1] for c in photos.card_codes(w, refs_dir)}
        tag = f"_{w.get('set')}-"
        lang = str(w.get("lang") or "english")
        for name in catalogue:
            num = name.rsplit("-", 1)[-1].split("_")[0]
            if tag in name and num in nums and photos.wants_print(w, name, refs_dir):
                for kind, _ in match.searches(w):
                    takers.setdefault((lang, name, kind), {})[w["_id"]] = w["who"]
    out: dict[tuple[str, str], dict[int, str]] = {}
    for (lang, name, _), ws in takers.items():
        if len(ws) > 1:
            out.setdefault((lang, name), {}).update(ws)
    return [
        {
            "card": name + ("" if lang == "english" else f" ({lang})"),
            "wants": [{"want_id": k, "who": v} for k, v in sorted(ws.items())],
        }
        for (lang, name), ws in sorted(out.items(), key=lambda x: x[0][1])
    ]


def ops_panel(db: DB, refs_dir: Path) -> dict[str, list[dict[str, Any]]]:
    """The want checks the ops page shows."""
    return {
        "never": never_matches(db),
        "wide": too_wide(db),
        "dupes": duplicates(db, refs_dir),
    }


def check_searches(db: DB, s: Settings, w: dict) -> dict:
    """Check the current searches without changing listings or sending alerts."""
    stored = {
        (r["item_id"], r["kind"]): r["want_id"]
        for r in db.all("SELECT item_id, kind, want_id FROM listings WHERE active = 1")
    }
    with BrowseAPI(s.ebay_client_id, s.ebay_client_secret) as b:
        off = printings.wrong(db, s).get(w["_id"], set())
        return explain(w, b, db.blocked() | off, stored)


def explain(
    w: dict, source: Searcher, blocked: set[str], stored: dict[tuple[str, str], int]
) -> dict[str, Any]:
    """Run the searches of a want now and say, row by row, whether it keeps the listing and if not why.
    ``stored`` maps (item id, kind) to the want a live listing is filed under, which differs from this
    want when a sibling print took it."""
    out: dict[str, Any] = {"want_id": w["_id"], "who": w["who"], "searches": [], "notes": []}
    if w.get("rawq") and w.get("raw", True) is False:
        out["notes"].append(RAW_OFF_NOTE)
    for kind, q in match.searches(w):
        got = source.search(match.live_url(kind, q))
        if got is None:
            out["searches"].append({"kind": kind, "query": q, "error": "the search failed"})
            continue
        rows = []
        for r in got:
            why = "blocked" if r["id"] in blocked else drop_reason(w, kind, r)
            rows.append(
                {
                    "item_id": r["id"],
                    "title": r["title"],
                    "price": r.get("price", ""),
                    "kept": why is None,
                    "reason": why,
                    "why": match.REASONS.get(why or "", "blocked" if why == "blocked" else ""),
                    "filed_under": stored.get((r["id"], kind)),
                }
            )
        kept = sum(1 for x in rows if x["kept"])
        out["searches"].append(
            {"kind": kind, "query": q, "returned": len(rows), "kept": kept, "rows": rows}
        )
    return out
