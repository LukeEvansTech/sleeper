"""Only games with star rarities use star prices."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest
from sleeper import match, sweep, value
from sleeper.db import DB, DEFAULTS

POKEMON = {"set": "PKM", "who": "Umbreon VMAX", "catalogue": "pokemon|en|swsh7|215"}


@pytest.mark.parametrize("extra", ["", "Alt Art", "Parallel", "Signature", "Serial", "★★"])
def test_a_pokemon_title_cannot_change_the_cap_or_hide_the_sales(extra):
    want = POKEMON | {"_id": 1}
    title = f"Umbreon VMAX 215/203 {extra} PSA 10"
    star = match.bucket(want, "psa", title)
    cap = match.ceiling(want, "psa", star, DEFAULTS)
    assert star == "-" and cap is None
    row = {"kind": "psa", "star": star, "usd": 70, "ship": 0, "cap": cap, "auction": 0}
    comp = value.Comp(40, 9, "2026-12-01", 35, 45)
    verdict = value.assess(row, want, {(1, "psa", "-"): comp}, [], {}, 40, 6)
    assert not verdict.is_deal and verdict.rating == "high"


def test_star_words_are_whole_words_and_star_games_still_use_them():
    for title in ("FIN #552 Starter Kit", "553 Starter Kit", "11 stars", "2-Starters"):
        assert match.stars(title) == "-"
    assert match.bucket({"set": "DBS"}, "raw", "2-Star") == "2"
    assert match.bucket({"catalogue": "ua|en|test|12"}, "psa", "1 star") == "1"
    assert match.bucket({"set": "EVA"}, "psa", "Alt Art") == "1"
    assert match.bucket({"set": "FIN"}, "raw", "Alt Art") == "-"
    assert match.bucket(POKEMON | {"grades": "any"}, "psa", "Alt Art PSA 9") == "g9"


def test_browser_sales_keep_grades_but_no_unrelated_stars(tmp_path):
    db = DB(tmp_path / "data.db")
    db.save_want(POKEMON)
    sale = POKEMON | {"kind": "psa", "usd": 50, "date": "2026-12-01", "title": "Alt Art"}
    batch = {
        "1": sale | {"star": 1},
        "2": sale | {"star": "g9s1"},
        "3": sale | {"star": None},
        "4": sale,
    }
    assert sweep.import_sold(db, batch) == 2
    assert [r["star"] for r in db.all("SELECT star FROM sold ORDER BY item_id")] == ["-", "g9"]


def test_migration_corrects_live_caps_preserves_history_and_runs_once(tmp_path):
    path = tmp_path / "data.db"
    db = DB(path)
    wid = db.save_want(POKEMON)
    ua = db.save_want({"set": "EVA", "who": "Rei", "family": 99})
    db.run("DELETE FROM kv WHERE key = 'stars_by_game'")
    for item, owner, active, star, price, deal in [
        ("1", wid, 1, "1", 70, 1),
        ("2", wid, 1, "1", 30, 1),
        ("3", wid, 0, "1", 70, 1),
        ("4", wid, 1, "g9s2", 30, 0),
        ("5", ua, 1, "1", 70, 1),
        ("6", wid, 1, "1", 30, 0),
    ]:
        db.run(
            "INSERT INTO listings (item_id, kind, want_id, active, title, usd, star, cap, deal, first_seen, last_seen) "
            "VALUES (?, 'psa', ?, ?, 'Alt Art', ?, ?, 80, ?, 'x', 'x')",
            item,
            owner,
            active,
            price,
            star,
            deal,
        )
    for item, owner, star in [("1", wid, "1"), ("2", wid, "g9s2"), ("3", 99, "2"), ("4", 100, "1")]:
        db.run(
            "INSERT INTO sold VALUES (?, ?, 'psa', ?, 30, '2026-12-01', 'Alt Art')",
            item,
            owner,
            star,
        )
    db = DB(path)
    assert [tuple(r) for r in db.all("SELECT star, cap, deal FROM listings ORDER BY item_id")] == [
        ("-", None, 0),
        ("-", None, 1),
        ("-", 80, 1),
        ("g9", None, 0),
        ("1", 80, 1),
        ("-", None, 0),
    ]
    assert [r["star"] for r in db.all("SELECT star FROM sold ORDER BY item_id")] == [
        "-",
        "g9",
        "2",
        "1",
    ]
    db.run("UPDATE sold SET star = '2' WHERE item_id = '1'")
    assert DB(path).one("SELECT star FROM sold WHERE item_id = '1'")["star"] == "2"


def test_migration_changes_only_the_bucket_of_already_ended_auctions(tmp_path):
    path = tmp_path / "data.db"
    db = DB(path)
    wid = db.save_want(POKEMON | {"family": 98, "rawmax": {"any": 25}})
    db.run("DELETE FROM kv WHERE key = 'stars_by_game'")
    for item, ends in [
        ("past", "2000-01-01T00:00"),
        ("sold", None),
        ("unsold", None),
        ("live", "2099-01-01T00:00"),
    ]:
        db.run(
            "INSERT INTO listings (item_id, kind, want_id, active, title, usd, star, cap, deal, first_seen, last_seen, auction, ends) "
            "VALUES (?, 'raw', ?, 1, 'Alt Art', 30, '1', 40, 1, 'x', 'x', 1, ?)",
            item,
            wid,
            ends,
        )
        if item in ("sold", "unsold"):
            db.run(
                "INSERT INTO outcomes (item_id, status, checked_at, first_checked_at) VALUES (?, ?, 'x', 'x')",
                item,
                item,
            )
    db.run("INSERT INTO sold VALUES ('sale', 98, 'raw', '1', 30, '2026-12-01', 'Alt Art')")
    db = DB(path)
    assert db.one("SELECT star FROM sold")["star"] == "-"
    assert {
        r["item_id"]: (r["star"], r["cap"], r["deal"]) for r in db.all("SELECT * FROM listings")
    } == {
        "past": ("-", 40, 1),
        "sold": ("-", 40, 1),
        "unsold": ("-", 40, 1),
        "live": ("-", 25, 0),
    }


def test_an_interrupted_migration_leaves_no_marker_or_partial_changes(tmp_path):
    path = tmp_path / "data.db"
    db = DB(path)
    wid = db.save_want(POKEMON)
    # Simulate an upgrade that also adds a column before the star correction fails.
    db.run("ALTER TABLE snipes DROP COLUMN gixen_account")
    db.run("DELETE FROM kv WHERE key = 'stars_by_game'")
    db.run("INSERT INTO sold VALUES ('sale', ?, 'psa', '1', 30, '2026-12-01', 'Alt Art')", wid)
    db.run(
        "INSERT INTO listings (item_id, kind, want_id, title, usd, star, first_seen, last_seen) "
        "VALUES ('ad', 'psa', ?, 'Alt Art', 70, '1', 'x', 'x')",
        wid,
    )
    db.run(
        "CREATE TRIGGER stop_update BEFORE UPDATE OF star ON listings BEGIN SELECT RAISE(ABORT, 'stop'); END"
    )
    with pytest.raises(sqlite3.IntegrityError, match="stop"):
        DB(path)
    assert not db.get("stars_by_game", False)
    column = "SELECT 1 FROM pragma_table_info('snipes') WHERE name = 'gixen_account'"
    assert not db.one(column)
    assert db.one("SELECT star FROM sold")["star"] == "1"
    db.run("DROP TRIGGER stop_update")
    with ThreadPoolExecutor(max_workers=4) as pool:
        for reopened in pool.map(DB, [path] * 4):
            assert reopened.one(column)
            assert reopened.one("SELECT star FROM sold")["star"] == "-"
            assert reopened.one("SELECT star FROM listings")["star"] == "-"
