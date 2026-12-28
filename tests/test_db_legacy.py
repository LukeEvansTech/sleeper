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


def test_an_old_alert_that_was_no_deal_is_told_from_one_that_was(tmp_path):
    db = DB(tmp_path / "sleeper.db")
    db.run("ALTER TABLE alerts DROP COLUMN deal")  # as before the column
    rows = [  # item, auction, ceiling, price told, title of its alert
        ("over", 0, 850, 900, "FIRST PSA 10: Zenos PSA 10 $900"),
        ("under", 0, 850, 800, "FIRST PSA 10: Zenos PSA 10 $800"),  # that was a deal too
        ("bid", 1, 850, 20, "RARE PSA 10: Zenos PSA 10 $20"),  # a first bid is no deal
        ("none", 0, None, 900, "RARE PSA 10: Zenos PSA 10 $900"),
        ("fair", 1, 290, 299, "FAIR PRICE: Vivi PSA 10, next bid $304.99"),
        ("good", 0, 850, 900, "GOOD: Zenos PSA 10 $900"),
        ("again", 0, 850, 900, "FIRST PSA 10: Zenos PSA 10 $990"),  # told since, with others
        ("lost", 0, 850, 900, None),
    ]
    for item, auction, cap, usd, title in rows:
        db.run(
            "INSERT INTO listings (item_id, kind, want_id, title, usd, star, auction, cap, "
            "first_seen, last_seen) VALUES (?, 'psa', 1, 't', 700, '-', ?, ?, 'a', 'b')",
            *(item, auction, cap),
        )
        db.run(
            "INSERT INTO alerts (item_id, kind, usd, sent) VALUES (?, 'psa', ?, ?)",
            *(item, usd, "2026-12-20 10:00:02"),
        )
        if title:
            db.run(
                "INSERT INTO fk_notifications (sent, title, body, open, status) "
                "VALUES (?, ?, '', ?, 'sent')",
                "2026-12-19 10:00:00" if item == "again" else "2026-12-20 10:00:00",
                *(title, f"deals/{item}/psa"),
            )
    for _ in range(2):  # a second open changes nothing
        db = DB(tmp_path / "sleeper.db")
        told = {r["item_id"] for r in db.all("SELECT item_id FROM alerts WHERE NOT deal")}
        assert told == {"over", "bid", "none", "fair"}
        db.run("UPDATE listings SET cap = 1")
