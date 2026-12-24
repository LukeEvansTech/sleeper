"""A database written by the pre-fieldkit code opens unchanged through the new DB class."""

import sqlite3

from sleeper.db import DB

# listings as first released: no ends, cur or slab columns; kv as the old code made it
OLD = """
CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE listings (
    item_id TEXT NOT NULL, kind TEXT NOT NULL, want_id INTEGER NOT NULL, title TEXT NOT NULL,
    usd REAL NOT NULL, ship REAL, star TEXT NOT NULL, auction INTEGER NOT NULL DEFAULT 0,
    bids TEXT NOT NULL DEFAULT '', time_left TEXT NOT NULL DEFAULT '', obo INTEGER NOT NULL DEFAULT 0,
    img TEXT NOT NULL DEFAULT '', cap REAL, deal INTEGER NOT NULL DEFAULT 0, art TEXT,
    first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, first_run INTEGER, last_run INTEGER,
    low_usd REAL, active INTEGER NOT NULL DEFAULT 1, PRIMARY KEY (item_id, kind)
);
INSERT INTO kv VALUES ('defaults', '{"psa_1star_max": 55}');
INSERT INTO listings (item_id, kind, want_id, title, usd, star, first_seen, last_seen)
VALUES ('1', 'psa', 7, 'old row', 12.5, '1', 'a', 'b');
"""


def test_old_database_opens_and_works(tmp_path):
    path = tmp_path / "sleeper.db"
    old = sqlite3.connect(path)
    old.execute("PRAGMA journal_mode=WAL")
    old.executescript(OLD)
    old.commit()
    old.close()

    db = DB(path)
    db = DB(path)  # a second open adds nothing and does not fail
    cols = {r["name"] for r in db.all("PRAGMA table_info(listings)")}
    assert {"ends", "cur", "slab"} <= cols
    assert db.defaults()["psa_1star_max"] == 55
    row = db.one("SELECT title, cur, slab FROM listings WHERE item_id = '1'")
    assert (row["title"], row["cur"], row["slab"]) == ("old row", "", None)
    db.put("baseline_done", True)
    wid = db.save_want({"name": "x"})
    assert db.get("baseline_done", False) is True and db.want(wid)["name"] == "x"
    db.run("UPDATE listings SET slab = ?, cur = 'USD' WHERE item_id = '1'", "{}")
    assert db.one("SELECT cur FROM listings")["cur"] == "USD"
    assert db.one("SELECT cur, seller_info FROM feed_listings")["cur"] == "USD"
