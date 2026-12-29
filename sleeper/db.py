"""SQLite storage. One connection per unit of work; WAL lets the web UI read while a sweep writes."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path

from fieldkit import db as fkdb
from fieldkit import llm_cache, notify, runs

from . import match, value

REPORT_RUNS = runs.Ledger(prefix="report_")

SCHEMA = """
-- Retain even if a want is deleted. Its Gixen commitment can outlive the want.
CREATE TABLE IF NOT EXISTS snipes (
    item_id TEXT PRIMARY KEY,
    want_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    printing TEXT NOT NULL,
    bid INTEGER NOT NULL,
    delivery INTEGER NOT NULL,
    median REAL NOT NULL,
    sales INTEGER NOT NULL,
    ends TEXT NOT NULL,
    revision TEXT NOT NULL,
    ticket TEXT NOT NULL,
    state TEXT NOT NULL,
    notified INTEGER NOT NULL DEFAULT 0,
    updated INTEGER NOT NULL
);
-- Opening a manual review creates no reservation or entry in Snipes.
CREATE TABLE IF NOT EXISTS bid_drafts (
    item_id TEXT PRIMARY KEY, kind TEXT NOT NULL, revision TEXT NOT NULL,
    ticket TEXT NOT NULL, expires INTEGER NOT NULL
);
-- A result belongs to a Gixen account, even for snipes placed outside Sleeper.
CREATE TABLE IF NOT EXISTS snipe_results (
    account TEXT NOT NULL,
    item_id TEXT NOT NULL,
    result TEXT NOT NULL,
    observed INTEGER NOT NULL,
    changed INTEGER NOT NULL,
    alert TEXT NOT NULL,
    PRIMARY KEY (account, item_id)
);
CREATE TABLE IF NOT EXISTS catalogue_cache (
    key TEXT PRIMARY KEY,
    body TEXT NOT NULL,
    expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS wants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    spec TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    created TEXT NOT NULL DEFAULT (datetime('now')),
    updated TEXT NOT NULL DEFAULT (datetime('now'))
);
-- a want whose card Luke now has: switched off, shown on the Owned page instead of Wants
CREATE TABLE IF NOT EXISTS owned (
    want_id INTEGER PRIMARY KEY,
    grade TEXT NOT NULL,
    owned_on TEXT NOT NULL DEFAULT (date('now'))
);
-- Market reports never write into the sale ledger used for deals or purchases.
CREATE TABLE IF NOT EXISTS report_data (
    want_id INTEGER NOT NULL REFERENCES wants(id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    identity TEXT NOT NULL,
    checked INTEGER NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY (want_id, source)
);
CREATE TABLE IF NOT EXISTS report_pop (
    want_id INTEGER NOT NULL REFERENCES wants(id) ON DELETE CASCADE,
    identity TEXT NOT NULL,
    source TEXT NOT NULL,
    star TEXT NOT NULL,
    day TEXT NOT NULL,
    gems INTEGER NOT NULL,
    total INTEGER NOT NULL,
    PRIMARY KEY (want_id, identity, source, star, day)
);
CREATE TABLE IF NOT EXISTS report_sales (
    item_id TEXT PRIMARY KEY,
    want_id INTEGER NOT NULL REFERENCES wants(id) ON DELETE CASCADE,
    identity TEXT NOT NULL,
    source TEXT NOT NULL,
    star TEXT NOT NULL,
    usd REAL NOT NULL,
    date TEXT NOT NULL,
    title TEXT NOT NULL,
    product TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS listings (
    item_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    want_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    usd REAL NOT NULL,
    ship REAL,
    star TEXT NOT NULL,
    auction INTEGER NOT NULL DEFAULT 0,
    bids TEXT NOT NULL DEFAULT '',
    time_left TEXT NOT NULL DEFAULT '',
    obo INTEGER NOT NULL DEFAULT 0,
    img TEXT NOT NULL DEFAULT '',
    cap REAL,
    deal INTEGER NOT NULL DEFAULT 0,
    art TEXT,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    first_run INTEGER,
    last_run INTEGER,
    low_usd REAL,
    active INTEGER NOT NULL DEFAULT 1,
    ends TEXT,
    PRIMARY KEY (item_id, kind)
);
CREATE TABLE IF NOT EXISTS favourites (
    item_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    PRIMARY KEY (item_id, kind),
    FOREIGN KEY (item_id, kind) REFERENCES listings(item_id, kind) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS listings_want ON listings (want_id);
-- CardTrader and TCGplayer belong on individual cards only. Keep the same boundary
-- for every feed, including alerts and the summary of listings that have since ended.
CREATE VIEW IF NOT EXISTS feed_listings AS
    SELECT * FROM listings WHERE item_id NOT LIKE 'ct%' AND item_id NOT LIKE 'tcg%';
CREATE TABLE IF NOT EXISTS sold (
    item_id TEXT PRIMARY KEY,
    want_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    star TEXT NOT NULL,
    usd REAL NOT NULL,
    date TEXT NOT NULL,
    title TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS sold_want ON sold (want_id, kind, star);
-- pricecharting.py: each set's list of cards as JSON, and when the page of each want was last read
CREATE TABLE IF NOT EXISTS price_sets (
    slug TEXT PRIMARY KEY,
    products TEXT NOT NULL DEFAULT '[]',
    read_at TEXT NOT NULL DEFAULT '',  -- the last complete read
    tried_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS price_reads (
    want_id INTEGER PRIMARY KEY,
    page TEXT NOT NULL,
    read_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS outcomes (
    item_id TEXT PRIMARY KEY,
    final_usd REAL,
    currency TEXT NOT NULL DEFAULT '',
    bids INTEGER,
    sold_qty INTEGER,
    status TEXT NOT NULL,  -- sold | unsold (final), on_sale (still listed), error (eBay gave no answer)
    ended_at TEXT,
    checked_at TEXT NOT NULL,
    first_checked_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pop (
    id INTEGER PRIMARY KEY,
    set_name TEXT NOT NULL,
    term TEXT,
    descr TEXT NOT NULL,
    gems INTEGER NOT NULL,
    total INTEGER NOT NULL,
    fetched TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    started TEXT NOT NULL DEFAULT (datetime('now')),
    finished TEXT,
    status TEXT NOT NULL DEFAULT 'running',
    trigger TEXT NOT NULL DEFAULT 'schedule',
    searches INTEGER NOT NULL DEFAULT 0,
    failed TEXT NOT NULL DEFAULT '[]',
    listings INTEGER NOT NULL DEFAULT 0,
    deals INTEGER NOT NULL DEFAULT 0,
    new_deals INTEGER NOT NULL DEFAULT 0,
    alerts TEXT NOT NULL DEFAULT '',
    error TEXT
);
CREATE TABLE IF NOT EXISTS alerts (
    item_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    usd REAL NOT NULL,
    run_id INTEGER,
    sent TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (item_id, kind)
);
CREATE TABLE IF NOT EXISTS paused_deliveries (
    item_id TEXT NOT NULL,
    cents INTEGER NOT NULL,
    failures INTEGER NOT NULL,
    PRIMARY KEY (item_id, cents)
);
CREATE TABLE IF NOT EXISTS run_alerts (
    run_id INTEGER NOT NULL,
    item_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    PRIMARY KEY (run_id, item_id, kind)
);
CREATE TABLE IF NOT EXISTS want_runs (
    run_id INTEGER NOT NULL,
    want_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    returned INTEGER NOT NULL,
    kept INTEGER NOT NULL,
    reasons TEXT NOT NULL,
    PRIMARY KEY (run_id, want_id, kind)
);
-- cards sent away to be graded (grading.py): a submission is one order to the grader
CREATE TABLE IF NOT EXISTS submissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    grader TEXT NOT NULL DEFAULT 'PSA',
    ref TEXT NOT NULL DEFAULT '',
    service TEXT NOT NULL DEFAULT '',
    sent_on TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'Preparing',
    notes TEXT NOT NULL DEFAULT '',
    cost REAL,
    created TEXT NOT NULL DEFAULT (datetime('now')),
    updated TEXT NOT NULL DEFAULT (datetime('now')),
    version INTEGER NOT NULL DEFAULT 1
);
-- one card per pasted line, as written; owner 'me' is Luke's, any other name someone else's
CREATE TABLE IF NOT EXISTS grading_cards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    submission_id INTEGER REFERENCES submissions (id) ON DELETE SET NULL,
    owner TEXT NOT NULL DEFAULT 'me',
    line TEXT NOT NULL,
    year TEXT NOT NULL DEFAULT '',
    game TEXT NOT NULL DEFAULT '',
    set_name TEXT NOT NULL DEFAULT '',
    number TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    variant TEXT NOT NULL DEFAULT '',
    want_id INTEGER,
    declared REAL,
    grade TEXT NOT NULL DEFAULT '',
    cert TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'in grading',  -- to submit | in grading | graded | moved | returned
    created TEXT NOT NULL DEFAULT (datetime('now')),
    updated TEXT NOT NULL DEFAULT (datetime('now')),
    version INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS blocked (
    item_id TEXT PRIMARY KEY,
    reason TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS printing_checks (  -- listings compared with the card's other printings
    item_id TEXT NOT NULL,
    want_id INTEGER NOT NULL,
    basis TEXT NOT NULL,  -- the want and its art as they were (printings._basis)
    img TEXT,
    other TEXT NOT NULL,  -- the other printing it is, '' for none
    made REAL NOT NULL,
    PRIMARY KEY (item_id, want_id)
);
"""

DEFAULTS = {"psa_1star_max": 80, "raw_1star_max": 20}
# PSA 10 share of all PSA grades per set (GemRate, 2026-11-04); a card's own pop wins when it has one.
GEM_RATES = {"FMA": 0.77, "EVA": 0.89, "CSM": 0.82, "AOT": 0.77}


# A paused or owned want is not swept, so nothing else would ever retire its listings: they would
# stay live, and its deals stay on the Deals page, as of the last sweep before the pause.
RETIRE_PAUSED = (
    "UPDATE listings SET active = 0 WHERE active = 1 "
    "AND want_id IN (SELECT id FROM wants WHERE enabled = 0)"
)


# For the alerts sent before the column: the history has the words of the last 1,000. One headed as a
# new PSA 10 or a fair auction was no deal, but for a fixed price within the ceiling. Any other
# counts as a deal, so that none is told twice.
TOLD_NO_DEAL = """
    UPDATE alerts SET deal = 0 WHERE EXISTS (
        SELECT 1 FROM listings l JOIN fk_notifications n
        ON n.open = 'deals/' || l.item_id || '/' || l.kind
        WHERE l.item_id = alerts.item_id AND l.kind = alerts.kind
        AND (l.auction OR l.cap IS NULL OR alerts.usd > l.cap)
        AND n.status = 'sent' AND n.sent BETWEEN datetime(alerts.sent, '-5 minutes') AND alerts.sent
        AND (n.title LIKE 'FIRST PSA 10:%' OR n.title LIKE 'RARE PSA 10:%'
             OR n.title LIKE 'FAIR PRICE:%'))
"""


def retire_worn_offers(c: sqlite3.Connection) -> None:
    """Retire older offers once, before the first sweep with condition filters."""
    if not c.execute(
        "INSERT OR IGNORE INTO kv (key, value) VALUES ('mint_offers_only', 'true')"
    ).rowcount:
        return
    rows = c.execute(
        "SELECT item_id, kind, title, seller_info, "
        "CASE WHEN json_valid(seller_info) THEN json_extract(seller_info, '$.condition') END AS cond "
        "FROM listings WHERE active AND (item_id LIKE 'ct%' OR item_id LIKE 'tcg%')"
    ).fetchall()
    for row in rows:
        # TCGplayer stored "card: condition, finish, sold by …". Older CardTrader
        # rows have "market · condition · …" instead of structured seller details.
        title = row["title"]
        if row["item_id"].startswith("tcg"):
            # The card may have been renamed. Ignore punctuation in the seller name.
            card = title.partition(", sold by ")[0]
            condition = card.rpartition(": ")[2].partition(",")[0]
        elif row["seller_info"]:
            condition = row["cond"]
        else:
            condition = title.partition(" · ")[2].partition(" · ")[0]
        if not match.mint_condition(condition):
            c.execute(
                "UPDATE listings SET active = 0 WHERE item_id = ? AND kind = ?",
                (row["item_id"], row["kind"]),
            )


def correct_stars(c: sqlite3.Connection) -> None:
    """Remove spurious stars once. Keep grades, alert history and ended deals as recorded."""
    if not c.execute(
        "INSERT OR IGNORE INTO kv (key, value) VALUES ('stars_by_game', 'true')"
    ).rowcount:
        return
    wants = {}
    families = {}
    for row in c.execute("SELECT id, spec FROM wants"):
        w = json.loads(row["spec"])
        wants[row["id"]] = w
        if w.get("family"):
            families[int(w["family"])] = w
    for row in c.execute(
        "SELECT item_id, want_id, star FROM sold WHERE star NOT IN ('-', '')"
    ).fetchall():
        owner = families.get(row["want_id"]) or wants.get(row["want_id"])
        if owner and (star := match.sale_bucket(owner, row["star"])) != row["star"]:
            c.execute("UPDATE sold SET star = ? WHERE item_id = ?", (star, row["item_id"]))
    # A listing can end between sweeps, before the next search clears its active flag.
    # Keep the original ceiling and deal flag for hindsight and the Ended page.
    for row in c.execute(
        """SELECT item_id, kind, want_id, star, usd, ship, auction, cap, deal,
                  active AND (ends IS NULL OR ends >= ?)
                    AND NOT EXISTS (SELECT 1 FROM outcomes o WHERE o.item_id = listings.item_id
                                    AND o.status IN ('sold', 'unsold')) AS live
             FROM listings WHERE star NOT IN ('-', '')""",
        (dt.datetime.now().isoformat(timespec="minutes"),),
    ).fetchall():
        w = wants.get(row["want_id"])
        if not w or (star := match.sale_bucket(w, row["star"])) == row["star"]:
            continue
        cap, deal = row["cap"], row["deal"]
        if row["live"]:
            cap = match.ceiling(w, row["kind"], star, DEFAULTS)
            # Never promote a held listing before a sweep has read its photo and rated it.
            deal = deal and value.wanted(dict(row) | {"cap": cap, "star": star})
        c.execute(
            "UPDATE listings SET star = ?, cap = ?, deal = ? WHERE item_id = ? AND kind = ?",
            (star, cap, deal, row["item_id"], row["kind"]),
        )


def migrate(c: sqlite3.Connection) -> None:
    # Roll back each new column with its backfill so a failed upgrade can retry both.
    c.execute("BEGIN IMMEDIATE")
    # A sweep and the approval worker can both see the same unsent result.
    fkdb.add_column(c, "snipes", "notifying_until", "INTEGER NOT NULL DEFAULT 0")
    fkdb.add_column(c, "snipes", "manual_kind", "TEXT")
    # What the receipts of an unsent alert are kept under. '' is an alert from before the column.
    fkdb.add_column(c, "snipes", "notice", "TEXT NOT NULL DEFAULT ''")
    # Older bids had no account column. Only bind a reservation seen on the last
    # polled account after approval, and leave conflicting histories for manual review.
    if fkdb.add_column(c, "snipes", "gixen_account", "TEXT"):
        c.execute("""UPDATE snipes AS s SET gixen_account=json_extract(k.value,'$.account')
               FROM kv k WHERE k.key='my_snipes' AND s.state IN ('scheduled','uncertain')
               AND json_extract(k.value,'$.checked')>s.updated
               AND (EXISTS (SELECT 1 FROM json_each(k.value,'$.items') j WHERE j.key=s.item_id)
                    OR EXISTS (SELECT 1 FROM snipe_results r WHERE r.item_id=s.item_id
                               AND r.account=json_extract(k.value,'$.account') AND r.changed>s.updated))
               AND NOT EXISTS (SELECT 1 FROM snipe_results r WHERE r.item_id=s.item_id
                               AND r.account!=json_extract(k.value,'$.account'))""")
    fkdb.add_column(c, "listings", "ends", "TEXT")  # auction end time, added 2026-11-05
    # the file name of the photo kept on the volume, '' until a sweep downloads it, 2026-12-13
    fkdb.add_column(c, "listings", "pic", "TEXT NOT NULL DEFAULT ''")
    # every photo of the listing at eBay's largest (JSON list), and the full-size copies kept of
    # them (JSON list of file names, '' until a sweep downloads them), 2026-12-14
    fkdb.add_column(c, "listings", "gallery", "TEXT NOT NULL DEFAULT ''")
    fkdb.add_column(c, "listings", "gallery_pics", "TEXT NOT NULL DEFAULT ''")
    # Cached checks are keyed by item number. Never bid on an auction with replaced photos.
    fkdb.add_column(c, "listings", "changed_photo", "INTEGER NOT NULL DEFAULT 0")
    # Seller and condition from the same offer as the asking price. Older rows have none.
    fkdb.add_column(c, "listings", "seller_info", "TEXT")
    # the listing's own currency (API searches only), 2026-11-06
    fkdb.add_column(c, "listings", "cur", "TEXT NOT NULL DEFAULT ''")
    # the slab label as read from the photo (JSON), added 2026-11-06
    fkdb.add_column(c, "listings", "slab", "TEXT")
    # an owned card's market price per copy from a price guide (Collectr), and its date, 2026-12-03
    fkdb.add_column(c, "owned", "market_usd", "REAL")
    fkdb.add_column(c, "owned", "market_on", "TEXT")
    # The actual purchase, independent of price guides and sold listings.
    fkdb.add_column(c, "owned", "paid_minor", "INTEGER")
    fkdb.add_column(c, "owned", "paid_currency", "TEXT")
    # the search had more results than are read (health.too_wide), 2026-12-28
    fkdb.add_column(c, "want_runs", "cut", "INTEGER NOT NULL DEFAULT 0")
    # whether the listing was a deal when its alert was sent, 2026-12-28
    if fkdb.add_column(c, "alerts", "deal", "INTEGER NOT NULL DEFAULT 1"):
        c.execute(TOLD_NO_DEAL)
    c.execute(RETIRE_PAUSED)  # those left live by pauses before 2026-12-10
    retire_worn_offers(c)
    correct_stars(c)


class DB(fkdb.DB):
    def __init__(self, path: Path):
        super().__init__(
            path,
            SCHEMA + llm_cache.SCHEMA + notify.SCHEMA + runs.SCHEMA + REPORT_RUNS.schema,
            migrate,
        )

    def defaults(self) -> dict:
        return {**DEFAULTS, **self.get("defaults", {})}

    def gem_rates(self) -> dict:
        return {**GEM_RATES, **self.get("gem_rates", {})}

    # --- wants ---
    def wants(self, enabled_only: bool = False) -> list[dict]:
        sql = "SELECT id, spec, enabled FROM wants"
        if enabled_only:
            sql += " WHERE enabled = 1"
        out = []
        for r in self.all(sql + " ORDER BY id"):
            w = json.loads(r["spec"])
            w["_id"], w["_enabled"] = r["id"], bool(r["enabled"])
            out.append(w)
        return out

    def want(self, want_id: int) -> dict | None:
        with self.tx() as c:
            c.execute("BEGIN")
            return self.read_want(c, want_id)

    @staticmethod
    def read_want(c: sqlite3.Connection, want_id: int) -> dict | None:
        """Read the want and its ownership from the same snapshot."""
        if not 0 < want_id < 2**63:
            return None
        r = c.execute("SELECT id, spec, enabled FROM wants WHERE id = ?", (want_id,)).fetchone()
        if not r:
            return None
        w = json.loads(r["spec"])
        w["_id"], w["_enabled"] = r["id"], bool(r["enabled"])
        w["_owned"] = DB.holding(c, want_id)
        return w

    def save_want(self, spec: dict, want_id: int | None = None, enabled: bool = True) -> int:
        clean = {k: v for k, v in spec.items() if not k.startswith("_")}
        if want_id is not None and self.one("SELECT 1 FROM owned WHERE want_id = ?", want_id):
            enabled = False  # an owned card stays off, whatever an import or the form says
        if spec.get("resume"):
            enabled = False  # paused for some days: watched() switches it on when the date comes
        body = json.dumps(clean, ensure_ascii=False)
        if want_id is None:
            return self.run("INSERT INTO wants (spec, enabled) VALUES (?, ?)", body, int(enabled))
        old = self.one("SELECT spec FROM wants WHERE id = ?", want_id)
        if (
            old and json.loads(old["spec"]) != clean
        ):  # tallies from the old settings say nothing now
            self.run("DELETE FROM want_runs WHERE want_id = ?", want_id)
        self.run(
            "UPDATE wants SET spec = ?, enabled = ?, updated = datetime('now') WHERE id = ?",
            body,
            int(enabled),
            want_id,
        )
        self.run(RETIRE_PAUSED)
        return want_id

    # --- owned ---
    @staticmethod
    def ownership(row: sqlite3.Row) -> dict:
        details = dict(row)
        del details["want_id"]
        return details

    @staticmethod
    def holding(c: sqlite3.Connection, want_id: int) -> dict | None:
        row = c.execute("SELECT * FROM owned WHERE want_id = ?", (want_id,)).fetchone()
        return DB.ownership(row) if row else None

    def owned(self) -> dict[int, dict]:
        """Ownership, purchase and valuation details by want id."""
        rows = self.all("SELECT o.* FROM owned o JOIN wants w ON w.id = o.want_id")
        return {r["want_id"]: self.ownership(r) for r in rows}

    def mark_owned(self, want_id: int, grade: str) -> bool:
        """Claim a want once. Only moving another graded copy can amend an existing grade."""
        with self.tx() as c:
            c.execute("BEGIN IMMEDIATE")
            if not c.execute("SELECT 1 FROM wants WHERE id = ?", (want_id,)).fetchone():
                raise KeyError(want_id)
            if c.execute("SELECT 1 FROM owned WHERE want_id = ?", (want_id,)).fetchone():
                return False
            self.own(c, want_id, grade)
            return True

    @staticmethod
    def own(c: sqlite3.Connection, want_id: int, grade: str) -> None:
        """Mark a want owned inside the caller's transaction, so another write can go with it."""
        c.execute(
            "INSERT INTO owned (want_id, grade) VALUES (?, ?) "
            "ON CONFLICT (want_id) DO UPDATE SET grade = excluded.grade",
            (want_id, grade),
        )
        c.execute("UPDATE wants SET enabled = 0 WHERE id = ?", (want_id,))
        c.execute(RETIRE_PAUSED)

    def set_market(self, want_id: int, usd: float, as_of: str) -> bool:
        """Store a price guide's market price per copy for an owned card; False if it is not owned."""
        if not self.one("SELECT 1 FROM owned WHERE want_id = ?", want_id):
            return False
        self.run(
            "UPDATE owned SET market_usd = ?, market_on = ? WHERE want_id = ?", usd, as_of, want_id
        )
        return True

    def watched(self) -> list[dict]:
        """The wants a sweep searches. A want whose pause for some days has run out is switched on
        first; owned cards stay off."""
        self.run(
            "UPDATE wants SET enabled = 1, spec = json_remove(spec, '$.resume'), "
            "updated = datetime('now') WHERE enabled = 0 "
            "AND json_extract(spec, '$.resume') <= date('now') "
            "AND id NOT IN (SELECT want_id FROM owned)"
        )
        return self.wants(enabled_only=True)

    def asleep(self) -> list[dict]:
        """The paused wants, owned cards apart: not swept, but a PSA 10 under value.ASLEEP is still told."""
        mine = self.owned()
        return [w for w in self.wants() if not w["_enabled"] and w["_id"] not in mine]

    def still_on(self, wants: dict[int, dict]) -> dict[int, dict]:
        """The wants a sweep read, without those paused, marked owned or deleted since. One it read
        as paused stays while it is: the sweep was started for its bargains."""
        on = {w["_id"] for w in self.wants(enabled_only=True)}
        asleep = {w["_id"] for w in self.asleep()}
        return {
            i: w
            for i, w in wants.items()
            if i in on or (i in asleep and not w.get("_enabled", True))
        }

    @staticmethod
    def want_again(c: sqlite3.Connection, want_id: int) -> None:
        c.execute("DELETE FROM owned WHERE want_id = ?", (want_id,))
        c.execute(  # an older pause for some days ends here too
            "UPDATE wants SET enabled = 1, spec = json_remove(spec, '$.resume') WHERE id = ?",
            (want_id,),
        )

    def blocked(self) -> set[str]:
        return {r["item_id"] for r in self.all("SELECT item_id FROM blocked")}
