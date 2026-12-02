"""Which wants can never match, and why the results of a search were dropped.

The settings of a want can rule out every listing while its page shows a plain "0 live", which reads as nothing
for sale. Each sweep records, per want and search, how many rows eBay returned, how many the want kept and
why the rest were dropped; a want that keeps nothing sweep after sweep, mostly for a missing required word,
is flagged on the ops page.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any, Protocol

from . import match, photos
from .db import DB

SWEEPS = 3  # sweeps in a row that must keep nothing before a want is flagged
KEEP_RUNS = 30  # tallies older than this many runs are deleted


class Searcher(Protocol):  # pylint: disable=too-few-public-methods
    def search(self, url: str) -> list[dict] | None: ...


def drop_reason(w: dict, kind: str, r: dict) -> str | None:
    """Why the sweep would not keep this row for the want, or None when it would."""
    why = match.why_dropped(w, kind, r["title"], r["text"])
    if why is None and match.money(r.get("price") or "") <= 0:
        return "price"
    return why


def tally(w: dict, rows_for: dict[str, list[dict] | None], blocked: set[str]) -> list[dict]:
    """Per search the want ran: rows returned, rows kept, and drop reasons. ``rows_for`` maps a kind to
    the rows its search returned (None when the search failed, which is left out)."""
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
    return out


def record(db: DB, run_id: int, want_id: int, tallies: list[dict]) -> None:
    for t in tallies:
        db.run(
            "INSERT OR REPLACE INTO want_runs (run_id, want_id, kind, returned, kept, reasons) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            run_id,
            want_id,
            t["kind"],
            t["returned"],
            t["kept"],
            json.dumps(t["reasons"]),
        )


def prune(db: DB, run_id: int) -> None:
    db.run("DELETE FROM want_runs WHERE run_id <= ?", run_id - KEEP_RUNS)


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
            words = w.get("match") or ("" if "q" in w else w["who"])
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


def raw_off(db: DB) -> list[dict[str, Any]]:
    """Enabled wants with a raw query that never runs: "raw": false switches the raw search off."""
    return [
        {"want_id": w["_id"], "who": w["who"], "rawq": w["rawq"]}
        for w in db.wants(enabled_only=True)
        if w.get("rawq") and w.get("raw", True) is False
    ]


# A print a card list names: "UE15BT/EVA-1-081_p1" (set prefix and parallel optional) or a bare "081".
Print = tuple[str | None, str, str | None]  # (set prefix, card number, parallel); None matches any


def read_prints(text: str) -> set[Print]:
    out: set[Print] = set()
    # "UEPR/FMA-AP01" has no "-1-", which photos.prints_in() needs; match.PRINT_ID reads it
    found = match.PRINT_ID.findall(text) + list(photos.prints_in(match.PRINT_ID.sub(" ", text)))
    for prefix, pid in found:
        number, _, parallel = pid.rsplit("-", 1)[-1].upper().partition("_")
        if prefix or parallel:
            out.add((prefix.upper() or None, number, parallel.lower() or ""))
        else:
            out.add((None, number, None))
    return out


def card_prints(w: dict) -> set[Print]:
    """The prints a want covers, as photos.py reads them: the prints its card list and its chosen art
    name, plus every print of a number listed on its own ("081") unless the want names its art. A
    print id with no set prefix and no parallel ("EVA-1-081") also stands for every print."""
    cards = str(w.get("cards") or "")
    out = read_prints(cards) | {p for x in w.get("refs") or [] for p in read_prints(Path(x).stem)}
    named = {n for _, n, _ in out}
    if not w.get("refs"):
        out |= {(None, n, None) for n in match.card_numbers(cards) - named}
    return out


def skipped(w: dict) -> set[Print]:
    """Prints left out by the art choices of a want."""
    return {p for x in w.get("skip") or [] for p in read_prints(Path(x).stem)}


def same_card(a: Print, b: Print) -> bool:
    return a[1] == b[1] and all(
        x is None or y is None or x == y for x, y in ((a[0], b[0]), (a[2], b[2]))
    )


def overlap(a: dict, pa: Print, b: dict, pb: Print) -> bool:
    """Both wants cover one print: the two match, and neither leaves the other's print out."""
    return (
        same_card(pa, pb)
        and not any(same_card(pb, s) for s in skipped(a) if pb[2] is not None)
        and not any(same_card(pa, s) for s in skipped(b) if pa[2] is not None)
    )


def duplicates(db: DB) -> list[dict[str, Any]]:
    """Cards that more than one enabled want of a set and language covers with the same kind of
    search. The sweep gives each listing to one of them, so the other shows nothing for it and its
    searches are spent twice. Usually a want split out of a family whose old copy is still on."""
    by_number: dict[tuple[str, str, str], list[tuple[dict, Print, set[str]]]] = {}
    for w in db.wants(enabled_only=True):
        kinds = {k for k, _ in match.searches(w)}
        key = (str(w.get("set") or ""), str(w.get("lang") or "english"))
        for p in card_prints(w):
            by_number.setdefault((*key, p[1]), []).append((w, p, kinds))
    out = []
    for (set_name, lang, number), entries in sorted(by_number.items()):
        hit: dict[int, str] = {}
        for i, (a, pa, ka) in enumerate(entries):
            for b, pb, kb in entries[i + 1 :]:
                if a["_id"] != b["_id"] and ka & kb and overlap(a, pa, b, pb):
                    hit[a["_id"]], hit[b["_id"]] = a["who"], b["who"]
        if hit:
            label = f"{set_name} {number}" + ("" if lang == "english" else f" ({lang})")
            out.append(
                {
                    "card": label.strip(),
                    "wants": [{"want_id": k, "who": v} for k, v in sorted(hit.items())],
                }
            )
    return out


def ops_panel(db: DB) -> dict[str, list[dict[str, Any]]]:
    """The want checks the ops page shows."""
    return {"never": never_matches(db), "raw_off": raw_off(db), "dupes": duplicates(db)}


def explain(
    w: dict, source: Searcher, blocked: set[str], stored: dict[tuple[str, str], int]
) -> dict[str, Any]:
    """Run the searches of a want now and say, row by row, whether it keeps the listing and if not why.
    ``stored`` maps (item id, kind) to the want a live listing is filed under, which differs from this
    want when a sibling print took it."""
    out: dict[str, Any] = {"want_id": w["_id"], "who": w["who"], "searches": [], "notes": []}
    if w.get("rawq") and w.get("raw", True) is False:
        out["notes"].append('rawq is set but "raw": false switches the raw search off')
    for kind, q in match.searches(w):
        got = source.search(match.search_url(q))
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
