"""Web UI and API. Every alert links to /deal/<item>/<kind>; a digest links to /run/<id>."""

from __future__ import annotations

import datetime as dt
import json
import math
import re
import urllib.parse
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import (
    HTMLResponse,
    PlainTextResponse,
    RedirectResponse,
)
from fastapi.templating import Jinja2Templates
from fieldkit import design, guard, images, metrics, notify, pages
from fieldkit import runs as ledger
from fieldkit import scheduler

from . import (
    api,
    cards,
    checklists,
    export,
    find,
    grading_web,
    mail_actions,
    match,
    owned,
    photos,
    pictures,
    quota,
    summary,
    sweep,
    tcgplayer,
    value,
    wantform,
)
from .config import Settings
from .db import DB
from .groups import GROUPS, grouped, moved, ordered_sets, todays
from .health import DELIVERED, ops_panel
from .layout import BUYS, KINDS, NAV, PRICE_SCALE, RUNS_PAGE, TABS, price_cap
from .trend import panels
from .wantform import remove_want, set_of, spec_from_form

HERE = Path(__file__).resolve().parent
SAFE_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,120}$")
RATING_ORDER = api.RATING_ORDER
SET_ORDER = "set_order"  # kv: set names in the order the pages list them
# A deal whose photo shows another card stays off the deals list, as it stays out of alerts.
MAIL_LOOK = design.mail("sleeper")
SHOWN = "coalesce(json_extract(art, '$.verdict'), '') != 'differs'"


def money(v) -> str:
    try:  # imported settings may hold numeric strings
        f = float(v)
    except (TypeError, ValueError):
        return ""
    if not math.isfinite(f):
        return ""
    return f"${f:,.2f}" if f < 100 else f"${f:,.0f}"


def bid(v) -> str:
    """A bid to the cent: the amount is chosen to the cent, so never round it."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return ""
    return f"${f:,.2f}" if math.isfinite(f) else ""


def buy_links(w: dict) -> list[tuple[str, str]]:
    """Other places to look for this card. eBay first (US view), then the shops Luke uses."""
    psa_q = match.searches(w)[0][1] if match.searches(w) else w["who"]
    plain = re.sub(r"\(.*?\)|-\S+|\bpsa 10\b", " ", psa_q)
    plain = re.sub(r"\s+", " ", plain).strip() or w["who"]
    enc = urllib.parse.quote_plus
    return [
        ("eBay: live PSA 10s", match.search_url(psa_q)),
        ("eBay: sold PSA 10s", match.search_url(psa_q, sold=True)),
        (
            "TCGplayer (raw)",
            f"https://www.tcgplayer.com/search/all/product?q={enc(plain)}",
        ),
        (
            "GameStop (PSA slabs)",
            f"https://www.gamestop.com/search/?q={enc(plain + ' psa 10')}",
        ),
        ("Mercari US", f"https://www.mercari.com/search/?keyword={enc(plain)}"),
        (
            "PWCC / Fanatics Collect",
            f"https://www.fanaticscollect.com/search?q={enc(plain)}",
        ),
    ]


def ends_at(r: dict) -> float:
    """Auction end as a timestamp; listings without one (not auctions, or not seen since) go last."""
    if not r.get("auction") or not r.get("ends"):
        return float("inf")
    return dt.datetime.fromisoformat(r["ends"]).timestamp()


BUY_FILTERS: dict[str, Callable[[dict], bool]] = {
    "": lambda r: True,
    "bin": lambda r: not r["auction"],
    "auction": lambda r: bool(r["auction"]),
    "offers": lambda r: bool(r["obo"]),
}
SHOWS = ("deals", "new", "all")
NEW_HOURS = 24  # the New view: deals first seen this recently


def new_since() -> str:
    """The first_seen (the sweep's naive local time) a deal needs to count as new."""
    return (dt.datetime.now() - dt.timedelta(hours=NEW_HOURS)).isoformat(timespec="seconds")


SORTS: dict[str, Callable[[dict], Any]] = {
    "deal": lambda r: (not r["deal"], RATING_ORDER.get(r["v"].rating, 9), r["v"].total),
    "price": lambda r: r["v"].total,
    "ending": lambda r: (ends_at(r), r["v"].total),
    "new": lambda r: -dt.datetime.fromisoformat(r["first_seen"]).timestamp(),
}


def snipe_bid(r: dict) -> float | None:
    """The bid a Gixen snipe defaults to: the verdict's max bid (value.snipe_bid). None when there is
    no bid that keeps it a deal, or it is below the next minimum bid."""
    best = r["v"].snipe
    return float(best) if best and best > 0 else None


def gixen_link(item_id: str, bid: float | None) -> str:
    """Gixen's add-snipe form with the item (and bid) filled in; Luke signs in and presses Add."""
    q = {"itemid": item_id} | ({"maxbid": f"{bid:.2f}"} if bid else {})
    return "https://www.gixen.com/autosnipe.php?" + urllib.parse.urlencode(q)


def create_app(s: Settings, db: DB | None = None, start_scheduler: bool = False) -> FastAPI:
    db = db or DB(s.common.db_path)
    app = FastAPI(
        title="sleeper",
        docs_url=None,
        redoc_url=None,
        # No login here, so no CSRF cookie: a write another site made the browser send is refused.
        dependencies=[Depends(guard.same_origin)],
    )
    hosts = guard.allowed_hosts(s.allowed_hosts, s.common.public_url)
    guard.warn_if_open(hosts, setting="SLEEPER_ALLOWED_HOSTS")
    app.add_middleware(guard.HostGuard, hosts=hosts)
    design.mount(app)

    tpl = Jinja2Templates(directory=HERE / "templates")
    tpl.env.filters["money"] = money
    tpl.env.filters["bid"] = bid
    tpl.env.filters["star"] = match.star_label
    tpl.env.filters["ebay_img"], tpl.env.filters["pic"] = pictures.sized, pictures.url
    tpl.env.filters["pct"] = pct
    tpl.env.filters["finish"] = cards.finish
    tpl.env.filters["rating_tone"] = rating_tone
    tpl.env.globals["gixen_link"] = gixen_link
    tpl.env.globals["caution"] = match.caution
    tpl.env.globals["listing_url"] = tcgplayer.listing_url
    tpl.env.globals["landed"] = lambda r, usd: usd + (r.get("ship") or 0)
    tpl.env.globals.update(version=s.common.version, new_hours=NEW_HOURS, pictures=pictures)
    tpl.env.globals["want_form"] = wantform
    tpl.env.globals["find"] = find
    tpl.env.globals.update(
        view_labels=cards.VIEW_LABELS,
        own=owned.OWN,
        grade_max=owned.GRADE_MAX,
        kind_label=match.label,
    )
    pages.register(tpl.env, "sleeper", TABS, tz=s.common.timezone)
    pages.errors(app, tpl, version=s.common.version)

    def when(iso: str) -> str:
        """An auction end in the app's timezone: '14:05 today', 'Fri 09:10'."""
        at = dt.datetime.fromisoformat(iso).astimezone(ZoneInfo(s.common.timezone))
        today = dt.datetime.now(ZoneInfo(s.common.timezone)).date()
        if at.date() == today:
            return f"{at:%H:%M} today"
        return f"{at:%a %H:%M}" if (at.date() - today).days < 6 else f"{at:%a %-d %b %H:%M}"

    tpl.env.filters["when"] = when
    tpl.env.filters["day"] = lambda at: f"{at.astimezone(ZoneInfo(s.common.timezone)):%A %-d %B}"
    progress: list[str] = []

    def art_choices(w: dict) -> list[dict]:
        skip = set_of(w.get("skip"))
        rarity = {**db.get("ref_labels", {}), **photos.listed_rarity(w)}
        return [
            {
                "name": r.name,
                "label": photos.label(r.name, rarity),
                "kept": r.name not in skip,
            }
            for r in photos.refs_for(w, s.refs_dir)
        ]

    def page(request: Request, name: str, **ctx) -> HTMLResponse:
        top = request.url.path.split("/")[1]
        return tpl.TemplateResponse(request, name, {"nav": NAV.get(top, top), **ctx})

    def job(trigger: str, want_ids: list[int] | None = None) -> bool:
        fresh = [True]

        def say(m: str) -> None:
            if fresh:  # the log restarts on a sweep's first line, never on a refused press
                progress.clear()
                fresh.clear()
            progress.append(f"{dt.datetime.now():%H:%M:%S} {m}")
            del progress[:-300]

        ran = sweep.run(db, s, trigger=trigger, want_ids=want_ids, progress=say) is not False
        if ran:  # a refused press must answer at once
            quota.left(s, fresh=True)  # what the sweep left of eBay's day, for /metrics
        return ran

    def start(trigger: str, want_ids: list[int] | None = None) -> bool | str:
        if trigger == "manual" and not want_ids and quota.short(db, s):
            return "ebay-limit"  # a scheduled sweep still runs: it ends at once if refused
        return ledger.begin(db, lambda t: job(t, want_ids), trigger)

    def render_summary(g: dict, img: Callable[[dict], str]) -> tuple[str, str]:
        """The summary email as (html, plain text)."""
        title = summary.subject(g)
        html = tpl.get_template("summary_email.html").render(
            g=g, img=img, link=s.common.link, cap=summary.MAX_CARDS, title=title, d=MAIL_LOOK
        )
        lines = [title, ""]
        for head, rows in (
            ("Auctions ending in the next 24 hours", g["ending"]),
            ("New graded deals", g["new_graded"]),
            ("New raw deals", g["new_raw"]),
            ("Other new listings on your wants (not deals)", g.get("new_other", [])),
        ):
            if rows:
                lines.append(head)
                for r in rows[: summary.MAX_CARDS]:
                    lines.append(
                        f"- {r['want']['who']}: {money(r['v'].total)} {r['v'].rating}"
                        f"{', max bid ' + bid(r['v'].snipe) if r['auction'] and r['v'].snipe else ''} "
                        f"{s.common.link('/deal/' + r['item_id'] + '/' + r['kind'])}"
                    )
                lines.append("")
        lines.append(f"{g['live']} deals live. All deals: {s.common.link('/')}")
        if g["runs"] == 0:
            lines.append("No sweeps ran since the last summary.")
        elif g["bad_runs"]:
            lines.append(
                f"{g['bad_runs']} of {g['runs']} sweeps had a problem: {s.common.link('/runs')}"
            )
        if g["failed_searches"]:
            lines.append(f"{g['failed_searches']} of {g['searches']:,} searches failed.")
        return html, "\n".join(lines)

    if start_scheduler:
        scheduler.start(s.schedule, s.common.timezone, lambda: start("schedule"))
        # a restart just before or during a sweep would otherwise cost it until the next time
        if scheduler.missed(s.schedule, s.common.timezone, ledger.last_started(db)):
            start("catch-up")
        if s.common.mail_on:
            scheduler.start(
                s.summary_schedule,
                s.common.timezone,
                lambda: summary.run(db, s, render_summary),
                name="summary email",
            )

    def card_index(show: str, current: int = 0) -> list[tuple[str, list[tuple[int, str]]]]:
        """Every enabled want (and the one on screen, paused or not) with its live listing count
        (deals only on the deals view), by set: the card picker on the listings page."""
        where = f"active = 1 AND deal = 1 AND {SHOWN}" if show != "all" else "active = 1"
        args = [new_since()] if show == "new" else []
        where += " AND first_seen >= ?" if args else ""
        live = {
            r["want_id"]: r["n"]
            for r in db.all(
                f"SELECT want_id, count(*) AS n FROM listings WHERE {where} GROUP BY want_id",
                *args,
            )
        }
        by_set: dict[str, list[dict]] = {}
        for w in db.wants():
            if not w["_enabled"] and w["_id"] != current:
                continue
            by_set.setdefault(w.get("set") or "Other", []).append(
                {
                    "id": w["_id"],
                    "who": w.get("who") or w.get("q", ""),
                    "n": live.get(w["_id"], 0),
                }
            )
        out = []
        for k, v in sorted(by_set.items()):
            v.sort(key=lambda w: w["who"].lower())
            out.append((k, [(w["id"], f"{w['who']} ({w['n']})") for w in v]))
        return out

    def scored(rows: list[dict]) -> list[dict]:
        wants = {w["_id"]: w for w in db.wants()}
        cmp, pop = sweep.context(db)
        sold_rows: list[dict] | None = None  # loaded only when a row has ended
        outs = {
            o["item_id"]: dict(o)
            for o in db.all("SELECT * FROM outcomes WHERE status IN ('sold', 'unsold')")
        }
        out = []
        for r in rows:
            w = wants.get(r["want_id"])
            if not w:
                continue
            r = dict(r)
            r["outcome"] = outs.get(r["item_id"])
            r["want"] = w
            r["v"] = sweep.verdict_for(db, s, r, w, cmp, pop)
            if r["outcome"] and r.get("auction"):
                if sold_rows is None:
                    sold_rows = [dict(x) for x in db.all("SELECT * FROM sold")]
                r["hindsight"] = hindsight(r, w, sold_rows, pop)
            r["artd"] = json.loads(r["art"]) if r.get("art") else {}
            r["bid_to"] = snipe_bid(r)
            # Gixen bids in the listing's own currency, so a dollar figure goes only on USD listings.
            r["gixen_bid"] = r["bid_to"] if r.get("cur") == "USD" else None
            out.append(r)
        return out

    def seen_before(seen: str | None, end: str | None) -> bool:
        """Was a sighting (sweep's naive local time) before the close (eBay's time, with offset)?"""
        try:
            a = dt.datetime.fromisoformat(str(seen)).astimezone()
            b = dt.datetime.fromisoformat(str(end).replace("Z", "+00:00")).astimezone()
        except ValueError:
            return False
        return a < b

    def hindsight(r: dict, w: dict, sold_rows: list[dict], pop: list[dict]) -> dict:
        """Would sleeper's max bid have won this ended auction? The max bid is recalculated for a
        minute before the end from sales on earlier days only (sold rows carry a date, not a time),
        so the result it judges never feeds it. The ceiling is the one the listing was stored with;
        pop and grading figures are today's. The winner's own maximum is hidden, so a max
        bid over the final price is "in range" (it beat every other bidder), never a sure win.
        """
        o = r["outcome"]
        end = o.get("ended_at") or r.get("ends")
        out: dict = {"comp": any(x["item_id"] == r["item_id"] for x in sold_rows)}
        try:
            at = dt.datetime.fromisoformat(str(end)[:16])
        except ValueError:
            return out | {"result": "unknown"}
        prior = [
            x
            for x in sold_rows
            if x["item_id"] != r["item_id"] and x["date"][:10] < at.date().isoformat()
        ]
        v = value.assess(
            r,
            w,
            value.comps(prior, at.date()),
            value.pop_for(pop, w),
            db.gem_rates(),
            s.grading_fee,
            s.grading_ship,
            now=at - dt.timedelta(minutes=1),
        )
        limit = v.limit
        bid = value.snipe_bid(limit) if limit is not None else None
        out["bid"] = bid
        final, bids = o.get("final_usd"), o.get("bids")
        # The bid sleeper last saw already sets a floor: assess() gives no snipe when the limit is
        # under the next bid eBay would take then, so that max bid could never have been placed.
        # Only a sighting from before the close counts: a later search can carry the final price.
        before = seen_before(r.get("last_seen"), end)
        placeable = v.snipe is not None or not before
        if bid is None:
            out["result"] = "no bid"  # no ceiling and no sales to set a limit
        elif bids is None:
            out["result"] = "unknown"  # eBay gave no bid count
        elif not placeable and not (final is not None and final < float(r["usd"])):
            # Under the next bid eBay would take when last seen (a cancelled bid can bring the
            # final under that price; then the final price decides below).
            seen = float(r["usd"])
            unbid = not r.get("bids") or str(r["bids"]).startswith("0")
            out["result"], out["need"] = "lost", seen + (0 if unbid else value.increment(seen))
        elif o["status"] == "unsold" and bids:
            out["result"] = "reserve"  # bids came in but the reserve was not met
        elif o["status"] == "unsold":
            # Nobody bid: the opening price would probably have taken it, unless a hidden reserve.
            start = float(r["usd"])
            out["result"], out["pay"] = ("open", start) if bid >= start else ("lost", None)
        elif final is None or bids == 0:
            out["result"] = "unknown"  # sold by offer or Buy It Now: no closing price
        elif bid > final:
            # It beat every bid but the winner's, whose maximum eBay never shows, and bid timing is
            # unknown, so this is a chance at it costing more than the final price, not a sure win.
            out["result"], out["pay"] = "range", final
        else:
            out["result"] = "lost"
        return out

    def gauges() -> dict:
        live = db.one(
            f"SELECT count(*) AS n FROM listings WHERE active = 1 AND deal = 1 AND {SHOWN}"
        )
        wants = db.one("SELECT count(*) AS n FROM wants WHERE enabled = 1")
        return {
            "run_in_progress": int(ledger.busy(db)),
            "live_deals": live["n"] if live else 0,
            "wants": wants["n"] if wants else 0,
            "photos_bytes": pictures.size(s.img_dir),
            **({"ebay_calls_left": calls} if (calls := quota.last()) >= 0 else {}),
        }

    metrics.mount(
        app,
        "sleeper",
        s.common.version,
        lambda: ledger.last_success(db, DELIVERED),
        gauges,
        what="End of the last sweep that searched and alerted without a failure.",
        db=db,
        schedule=s.schedule,
        tz=s.common.timezone,
    )

    def listed(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        show: str, want: int, set_: str, kind: str, buy: str, sort: str, max_: str, *more: str
    ) -> dict:
        """The live listings a set of filters shows, for the listings page and the API. more is
        the phone's: what to find, then how much of the card is held (grading_web.HELD)."""
        q, held = (*more, "", "")[:2]
        sql = "SELECT * FROM listings WHERE active = 1"
        args: list = []
        cur_want = db.want(want) if want else None
        if want and not cur_want:  # detail as before: the API answers with it too
            raise pages.not_found("want not found", "Open Wants", "/wants")
        if cur_want:
            sql += " AND want_id = ?"
            args.append(want)
        show = show if show in SHOWS else "all"
        if show != "all":
            sql += f" AND deal = 1 AND {SHOWN}"
        if show == "new":
            sql += " AND first_seen >= ?"
            args.append(new_since())
        rows = scored([dict(r) for r in db.all(sql, *args)])
        if set_ and not cur_want:  # a card picked from another set keeps its own listings
            rows = [r for r in rows if r["want"].get("set") == set_]
        rows = [r for r in rows if find.matches(q, find.listing(r))]
        rows = grading_web.keep(db, rows, held)
        marked = checklists.marker(db, grading_web.held(db, [])[0])
        rows = [r | {"mark": marked(r["want"])} for r in rows]
        cap = price_cap(max_)
        if cap:
            rows = [r for r in rows if r["v"].total <= cap]
        kind = kind if kind in ("psa", "raw") else ""
        buy = buy if buy in BUY_FILTERS else ""
        sort = sort if sort in SORTS else "price" if cur_want and show == "all" else "deal"
        # each chip counts what it would show with the other filter kept
        counts = {
            "kind": {
                k: sum(1 for r in rows if (not k or r["kind"] == k) and BUY_FILTERS[buy](r))
                for k in ("", "psa", "raw")
            },
            "buy": {
                b: sum(1 for r in rows if (not kind or r["kind"] == kind) and f(r))
                for b, f in BUY_FILTERS.items()
            },
        }
        rows = [r for r in rows if (not kind or r["kind"] == kind) and BUY_FILTERS[buy](r)]
        rows.sort(key=SORTS[sort])
        return {
            "rows": rows,
            "counts": counts,
            "want": cur_want,
            "show": show,
            "kind": kind,
            "buy": buy,
            "sort": sort,
            "cap": cap,
        }

    @app.get("/", response_class=HTMLResponse)
    def home(
        request: Request,
        set: str = "",
        kind: str = "",
        show: str = "deals",
        want: int = 0,
        buy: str = "",
        sort: str = "",
        max: str = "",  # pylint: disable=redefined-builtin
        group: str = "",
        q: str = "",
    ):
        got = listed(show, want, set, kind, buy, sort, max, q)
        rows, counts, cur_want, cap = got["rows"], got["counts"], got["want"], got["cap"]
        show, kind, buy, sort = got["show"], got["kind"], got["buy"], got["sort"]
        group = group if group in GROUPS else "kind" if cur_want else "rating"
        set_order = db.get(SET_ORDER, [])
        sets = ordered_sets((w.get("set", "") for w in db.wants()), set_order)
        picker = card_index(show, want)
        last = db.one("SELECT * FROM runs ORDER BY id DESC LIMIT 1")
        art = photos.refs_for(cur_want, s.refs_dir) if cur_want else []
        kept = [r for r in art if r.name not in set_of((cur_want or {}).get("skip"))]
        pop_note = ""
        if cur_want:
            pop = [dict(r) for r in db.all("SELECT * FROM pop")]
            pop_note = value.pop_line(cur_want, value.pop_for(pop, cur_want), db.gem_rates())
        # A ?max= off the scale (an old link) stays a choice, so the form shows it.
        prices = sorted({*PRICE_SCALE, cap} - {0})
        lead, rest = todays(rows) if show == "deals" else ([], rows)
        return page(
            request,
            "home.html",
            want_art=(kept or art)[0].name if art else "",
            pop_note=pop_note,
            groups=[*lead, *grouped(rest[:400], group, SORTS[sort], set_order)],
            tiles=cards.listing_groups(lead, rest[:400], pictures.url),
            group=group,
            group_options=[(k, v[0]) for k, v in GROUPS.items()],
            total=len(rows),
            sets=sets,
            cur_set=set,
            kind=kind,
            buy=buy,
            sort=sort,
            counts=counts,
            picker=picker,
            price_max=cap,
            price_choices=[(v, f"Up to {money(v)}") for v in prices],
            kind_choices=[(k, f"{label} ({counts['kind'][k]})") for k, label in KINDS],
            buy_choices=[(b, f"{label} ({counts['buy'][b]})") for b, label in BUYS],
            show=show,
            cur_want=cur_want,
            trends=panels(db, cur_want, kind) if cur_want else [],
            last=last,
            running=ledger.busy(db),
        )

    def ended_rows(q: str = "") -> dict:
        """Deals and alerts whose listing has since ended, newest first, with how each finished."""
        rows = scored(
            [
                dict(r)
                for r in db.all(
                    """SELECT l.* FROM listings l JOIN outcomes o ON o.item_id = l.item_id
                        WHERE o.status IN ('sold', 'unsold') AND coalesce(json_extract(l.art, '$.verdict'), '') != 'differs'
                          AND (l.deal = 1 OR EXISTS (SELECT 1 FROM alerts a
                                 WHERE a.item_id = l.item_id AND a.kind = l.kind))
                        ORDER BY coalesce(o.ended_at, o.checked_at) DESC, l.item_id"""
                )
            ]
        )
        rows = [r for r in rows if find.matches(q, find.listing(r))]
        sold = sum(1 for r in rows if r["outcome"]["status"] == "sold")
        tally = {
            k: sum(1 for r in rows if (r.get("hindsight") or {}).get("result") == k)
            for k in ("open", "range", "lost")
        }
        return {"rows": rows[:400], "total": len(rows), "sold": sold, "tally": tally}

    @app.get("/ended", response_class=HTMLResponse)
    def ended(request: Request, q: str = ""):
        got = ended_rows(q)
        return page(
            request,
            "ended.html",
            tiles=cards.grouped(cards.listing_tiles(got["rows"], pictures.url)),
            **got,
        )

    def deal_ctx(item_id: str, kind: str) -> dict:
        """One listing with everything its deal page shows."""
        row = db.one("SELECT * FROM listings WHERE item_id = ? AND kind = ?", item_id, kind)
        if not row:
            raise pages.not_found("listing not found", "Open Deals", "/")
        found = scored([dict(row)])
        if not found:
            raise pages.not_found("its want was deleted", "Open Deals", "/")
        r = found[0]
        w = r["want"]
        cmp, pop = sweep.context(db)
        card_comps = sorted(
            [(k[1], k[2], c) for k, c in cmp.items() if k[0] == match.comp_id(w)],
            key=lambda x: (x[0], x[1]),
        )
        recent = db.all(
            "SELECT * FROM sold WHERE want_id = ? ORDER BY date DESC LIMIT 12",
            match.comp_id(w),
        )
        others = scored(
            [
                dict(x)
                for x in db.all(
                    "SELECT * FROM listings WHERE want_id = ? AND active = 1 AND NOT "
                    "(item_id = ? AND kind = ?) ORDER BY usd LIMIT 8",
                    w["_id"],
                    item_id,
                    kind,
                )
            ]
        )
        return {
            "r": r,
            "w": w,
            "card_comps": card_comps,
            "recent": recent,
            "others": others,
            "pop": value.pop_for(pop, w)[:10],
            "refs": [p.name for p in photos.refs_for(w, s.refs_dir)],
            "links": buy_links(w),
            "alerted": db.one("SELECT * FROM alerts WHERE item_id = ? AND kind = ?", item_id, kind),
            # first and last seen are the sweep's naive local time: give them its zone
            "seen": [
                dt.datetime.fromisoformat(r[k]).astimezone() for k in ("first_seen", "last_seen")
            ],
        }

    @app.get("/deal/{item_id}/{kind}", response_class=HTMLResponse)
    def deal(request: Request, item_id: str, kind: str):
        return page(request, "deal.html", **deal_ctx(item_id, kind))

    def block_listing(item_id: str, reason: str) -> None:
        db.run(
            "INSERT OR REPLACE INTO blocked (item_id, reason) VALUES (?, ?)",
            item_id,
            reason[:200],
        )
        db.run("UPDATE listings SET active = 0 WHERE item_id = ?", item_id)

    @app.post("/deal/{item_id}/{kind}/block")
    def block(item_id: str, reason: str = Form("not wanted")):
        block_listing(item_id, reason)
        return RedirectResponse("/", status_code=303)  # gone from the list it came from

    mail_actions.mount(app, tpl, db, s.common, block_listing)

    @app.get("/run/{run_id}", response_class=HTMLResponse)
    def run_page(request: Request, run_id: int):
        run = db.one("SELECT * FROM runs WHERE id = ?", run_id)
        if not run:
            raise pages.not_found("Run not found", "Open Runs", "/runs")
        rows = scored(
            [
                dict(r)
                for r in db.all(
                    "SELECT l.* FROM listings l JOIN run_alerts a ON a.item_id = l.item_id "
                    "AND a.kind = l.kind WHERE a.run_id = ?",
                    run_id,
                )
            ]
        )
        if not rows:
            rows = scored(
                [
                    dict(r)
                    for r in db.all(
                        "SELECT * FROM listings WHERE last_run = ? AND deal = 1", run_id
                    )
                ]
            )
        rows.sort(key=lambda r: (RATING_ORDER.get(r["v"].rating, 9), r["v"].total))
        return page(
            request,
            "run.html",
            run=run,
            rows=rows,
            failed=json.loads(run["failed"] or "[]"),
        )

    # --- wants ---
    api.add_routes(
        app,
        db,
        s,
        api.Views(
            listed,
            ended_rows,
            deal_ctx,
            block_listing,
            scored,
            lambda w: set_of(w.get("skip")),
        ),
        new_since,
        NEW_HOURS,
        gixen_link,
    )
    export.add_routes(app, db, s.refs_dir, tpl, SET_ORDER, lambda w: set_of(w.get("skip")))
    owned.add_routes(app, db, s.refs_dir, page)
    grading_web.add_routes(app, db, s.refs_dir, page)
    wantform.add_routes(app, db)

    @app.get("/wants", response_class=HTMLResponse)
    def wants_page(request: Request, set: str = "", sort: str = "", held: str = ""):
        in_set = [w for w in owned.unowned(db) if not set or w.get("set") == set]
        have, wants = grading_web.held(db, in_set, held)
        marked = checklists.marker(db, have)
        counts = {
            (r["want_id"]): (r["n"], r["d"])
            for r in db.all(
                f"SELECT want_id, count(*) AS n, sum(deal AND {SHOWN}) AS d FROM listings WHERE active = 1 "
                "GROUP BY want_id"
            )
        }
        sets = ordered_sets((w.get("set", "") for w in owned.unowned(db)), db.get(SET_ORDER, []))
        # the sub-sets show what is held as well as wanted, so the owned wants are in, last
        mine = [w for w in db.wants() if not set or w.get("set") == set]
        still = {w["_id"] for w in in_set}
        mine.sort(
            key=lambda w: (
                w["_id"] not in still,
                sets.index(w.get("set", "")) if w.get("set", "") in sets else len(sets),
                cards.want_order(w, by=sort),
            )
        )
        thumbs = photos.thumbs(mine, s.refs_dir)

        def tile(w: dict) -> dict:
            return {
                "id": f"want-{w['_id']}",
                "href": f"/?want={w['_id']}&show=all&view=cards",
                "name": w["who"],
                "pic": (f"/refs/{thumbs[w['_id']]['name']}" if w["_id"] in thumbs else ""),
                "closed": not w.get("_enabled"),
                "franchise": cards.of(w),
                "q": find.want(w),
            }

        copies = checklists.loose(db)
        subs = checklists.view(mine, have, db.owned(), tile, request.query_params, copies)
        # cut down after the sub-sets are counted, so "5 of 41 held" stays true of the sub-set
        by_id = {f"want-{w['_id']}": w for w in wants}
        tiles, groups = [], []
        for name, parts in subs:
            rows = [
                (title, [by_id[t["id"]] for t in ts if t["id"] in by_id]) for title, ts in parts
            ]
            if rows := [x for x in rows if x[1]]:
                groups.append((name, sum(len(ws) for _, ws in rows), rows))
            # a My copies filter shows the wants it picked, with no gaps and no unlinked copies
            kept = [(title, [t for t in ts if not held or t["id"] in by_id]) for title, ts in parts]
            kept = [
                (title, [t | {"caption": cards.pills(t["caption"])} for t in ts])
                for title, ts in kept
                if ts
            ]
            if kept:
                tiles.append((name, kept))
        return page(
            request,
            "wants.html",
            wants=wants,
            groups=groups,
            tiles=tiles,
            counts=counts,
            sets=sets,
            cur_set=set,
            thumbs=thumbs,
            defaults=db.defaults(),
            marked=marked,
        )

    @app.post("/wants/sets/move")
    async def wants_set_move(request: Request):
        form = await request.form()
        name = str(form.get("set", ""))
        step = {"up": -1, "down": 1}.get(str(form.get("dir", "")), 0)
        sets = ordered_sets((w.get("set", "") for w in owned.unowned(db)), db.get(SET_ORDER, []))
        db.put(SET_ORDER, moved(sets, name, step))
        anchor = urllib.parse.quote(f"set-{name.lower()}-row")
        return RedirectResponse(f"/wants?view=table#{anchor}", status_code=303)

    @app.post("/wants/defaults")
    async def wants_defaults(request: Request):
        form = await request.form()
        cur = db.defaults()
        for key in ("psa_1star_max", "raw_1star_max"):
            raw = str(form.get(key, "")).strip().lstrip("$").replace(",", "")
            try:
                val = float(raw)
            except ValueError as e:
                raise HTTPException(400, f"{key} must be a number") from e
            if not math.isfinite(val) or val < 0:
                raise HTTPException(400, f"{key} must be a number of zero or more")
            cur[key] = val
        db.put("defaults", cur)
        return RedirectResponse("/wants", status_code=303)

    @app.get("/wants/new", response_class=HTMLResponse)
    def want_new(request: Request):
        return page(
            request,
            "want_form.html",
            w={"set": "", "who": ""},
            extra="{}",
            error="",
            art=[],
        )

    @app.get("/wants/{want_id}", response_class=HTMLResponse)
    def want_edit(request: Request, want_id: int):
        w = db.want(want_id)
        if not w:
            raise pages.not_found("Want not found", "Open Wants", "/wants")
        extra = {k: v for k, v in w.items() if k not in FORM_KEYS and not k.startswith("_")}
        held = {k: v for k, v in (w.get("max") or {}).items() if k.startswith("g")}
        extra |= {"max": held} if held else {}  # a grade bucket's ceiling has no box of its own
        return page(
            request,
            "want_form.html",
            w=w,
            extra=json.dumps(extra, indent=1, ensure_ascii=False),
            error="",
            art=art_choices(w),
        )

    @app.post("/wants")
    async def want_save(request: Request):
        data = await request.form()
        form: dict = dict(data)
        form["keep"] = [str(x) for x in data.getlist("keep")]
        form["art_all"] = [str(x) for x in data.getlist("art_all")]
        want_id = int(str(form["_id"])) if form.get("_id") else None
        old = db.want(want_id) if want_id is not None else None
        form["prev_skip"] = sorted(set_of((old or {}).get("skip")))
        try:
            spec = spec_from_form(form)
        except ValueError as e:
            echo = form_echo(form, want_id)
            return page(
                request,
                "want_form.html",
                w=echo,
                extra=form.get("extra", "{}"),
                error=str(e),
                art=art_choices(echo),
            )
        new_id = wantform.save(db, spec, want_id, enabled=form.get("enabled") == "on")
        return RedirectResponse(f"/wants/{new_id}", status_code=303)

    @app.post("/wants/{want_id}/delete")
    def want_delete(want_id: int):
        remove_want(db, want_id)
        return RedirectResponse("/wants", status_code=303)

    @app.post("/wants/{want_id}/sweep")
    def want_sweep(want_id: int):
        w = db.want(want_id)
        if not w:
            raise pages.not_found("Want not found", "Open Wants", "/wants")
        start("manual", want_ids=[want_id])
        return RedirectResponse("/runs", status_code=303)

    def runs_context(_request: Request) -> dict:
        return {
            "nav": "runs",
            "run_codes": {"ebay-limit": ("warn", quota.short(db, s) or "Run it again.")},
            "log": list(progress),
            "channels": len([u for u in s.common.apprise_urls.split(",") if u.strip()]),
            "public_url": s.common.public_url,
            "defaults": db.defaults(),
            "gem_rates": db.gem_rates(),
            **ops_panel(db, s.refs_dir),
        }

    pages.runs_page(
        app,
        tpl,
        db=db,
        **RUNS_PAGE,
        schedule=s.schedule,
        tz=s.common.timezone,
        template="runs.html",
        context=runs_context,
    )
    pages.run_now(app, start=start)
    pages.notifications_page(app, tpl, db=db, context=lambda _r: {"nav": "notifications"})

    @app.get("/ops")
    def old_runs(request: Request):
        return RedirectResponse(pages.href("/runs", request.query_params), status_code=301)

    @app.get("/summary", response_class=HTMLResponse)
    def summary_page(request: Request):
        return page(
            request,
            "summary.html",
            mail_on=s.common.mail_on,
            to=s.common.mail_to,
            summary_schedule=s.summary_schedule,
            next_at=scheduler.next_time(s.summary_schedule, s.common.timezone),
            last_result=db.get("summary_last_result", ""),
        )

    @app.get("/summary/next", response_class=HTMLResponse)
    def summary_next():
        """The next summary as the mail would be, photos from eBay; the Summary page frames it."""
        html = render_summary(summary.gather(db, s), summary.web_img)[0]
        # inside the page's frame a link opens in the whole window, not in the frame
        return HTMLResponse(html.replace("<head>", '<head><base target="_top" />', 1))

    @app.get("/summary/last", response_class=HTMLResponse)
    def summary_last():
        html = db.get(summary.LAST_HTML, "")
        if not html:
            raise pages.not_found("No summary has been sent yet", "Open Summary", "/summary")
        return HTMLResponse(html)

    @app.post("/summary/send")
    def summary_send():
        if not s.common.mail_on:
            raise HTTPException(409, "the summary email is not configured")
        summary.run(db, s, render_summary)
        return RedirectResponse("/summary", status_code=303)

    @app.get("/ops/log", response_class=PlainTextResponse)
    def ops_log() -> str:
        return "\n".join(progress)

    @app.post("/ops/test-alert")
    def ops_test():
        c = s.common
        text = ("sleeper test alert", "Tap to open the deal list.", c.link("/"), "Open sleeper")
        res = notify.send(c.apprise_urls, *text, db=db, common=c, open="deals")
        return PlainTextResponse(res)

    # --- import, images ---
    @app.post("/api/import")
    async def api_import(request: Request) -> dict:
        """Load a wantwatch export: {wants, defaults, block, gem_rates, pop: {fetched, rows}, sold}."""
        return sweep.load_export(db, await request.json())

    @app.post("/api/sold")
    async def api_sold(request: Request) -> dict:
        body = await request.json()
        return {"added": sweep.import_sold(db, body.get("sold", {}))}

    @app.put("/api/refs/{name}")
    async def api_ref(name: str, request: Request) -> dict:
        if not SAFE_NAME.match(name) or not name.lower().endswith((".jpg", ".jpeg", ".png")):
            raise HTTPException(400, "bad file name")
        data = await request.body()
        if not 1000 < len(data) < 15_000_000:
            raise HTTPException(400, "image size out of range")
        (s.refs_dir / name).write_bytes(data)
        db.run("UPDATE listings SET art = NULL WHERE art IS NOT NULL")  # judge again, matches too
        return {"stored": name, "bytes": len(data)}

    @app.get("/api/refs")
    def api_refs() -> list[str]:
        return sorted(p.name for p in s.refs_dir.iterdir())

    pictures.add_small(app, s.refs_dir, s.common.data_dir / "small")
    images.mount(app, s.img_dir)  # kept listing photos: named by content, so kept for good

    def picture(request: Request, base: Path, name: str):
        """A name here is a card's or an item's, reused for new content: kept a day, then checked."""
        if not SAFE_NAME.match(name):
            raise HTTPException(404, "no such image")
        kind = "image/png" if name.lower().endswith(".png") else "image/jpeg"
        return images.response(request, base / name, max_age=86400, media_type=kind)

    @app.get("/refs/{name}")
    def ref_file(request: Request, name: str):
        return picture(request, s.refs_dir, name)

    @app.get("/photos/{name}")
    def photo_file(request: Request, name: str):
        return picture(request, s.photos_dir, name)

    return app


def rating_tone(
    rating: str,
) -> str:  # shared badge colour; an unrated listing gets none
    return {"great": "ok", "good": "ok", "fair": "warn", "high": "bad"}.get(rating, "")


def pct(v) -> str:
    """A rate as a percentage, tolerating the strings and nulls /api/import accepts."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "not set"
    return f"{f:.0%}" if math.isfinite(f) else "not set"


def form_echo(form: dict, want_id: int | None) -> dict:
    """The submitted form in the shape the template reads, so a validation error loses nothing."""
    w: dict = {k: str(v) for k, v in form.items() if isinstance(v, str) and not k.startswith("max")}
    for key, prefix in (("max", "max_"), ("rawmax", "rawmax_")):
        w[key] = {b: str(form[prefix + b]) for b in ("1", "2", "3", "any") if form.get(prefix + b)}
    w["refs"] = [r.strip() for r in str(form.get("refs", "")).split(",") if r.strip()]
    w["_enabled"] = form.get("enabled") == "on"
    w["raw"] = form.get("slab_only") != "on"
    keep = set(form.get("keep") or [])
    w["skip"] = [a for a in form.get("art_all") or [] if a not in keep]
    if want_id is not None:
        w["_id"] = want_id
    return w


FORM_KEYS = set("set who q rawq need id max rawmax refs cards notes skip raw".split())
