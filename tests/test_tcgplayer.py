"""TCGplayer listings join the raw listings of a want, and a failed read never retires them."""

import datetime as dt

from fieldkit import notify, runs
from sleeper import summary, sweep, tcgplayer
from sleeper.db import DB
from test_web import FakeBrowser, env  # noqa: F401  pylint: disable=unused-import

FEED = {
    "results": [
        {
            "totalResults": 1,
            "results": [
                {
                    "listingId": 77.0,
                    "price": 1400.0,
                    "shippingPrice": 1.99,
                    "condition": "Near Mint",
                    "printing": "Normal",
                    "sellerName": "Shop",
                }
            ],
        }
    ]
}


def test_feed_rows_and_failures():
    assert tcgplayer.listings(1, post=lambda _p: FEED) == [
        {
            "id": "tcg77",
            "usd": 1400.0,
            "ship": 1.99,
            "foil": False,
            "title": "Near Mint, non-foil, sold by Shop on TCGplayer",
        }
    ]
    empty = {"results": [{"totalResults": 0, "results": []}]}
    assert tcgplayer.listings(1, post=lambda _p: empty) == []
    lost = {"results": [{"totalResults": 4, "results": []}]}
    assert tcgplayer.listings(1, wait=0, post=lambda _p: lost) is None

    def refused(_p):
        raise OSError("403")

    assert tcgplayer.listings(1, wait=0, post=refused) is None


def test_each_finish_takes_its_own_copies(monkeypatch):
    plain = {"id": "tcg1", "usd": 10.0, "ship": 0.0, "foil": False, "title": "Near Mint, non-foil"}
    foil = plain | {"id": "tcg2", "foil": True, "title": "Near Mint, Foil"}
    monkeypatch.setattr(tcgplayer, "listings", lambda _p: [plain, foil])

    def taken(who, **more):
        w = {"_id": 1, "who": who, "tcgplayer": 5, "raw_max": 30, **more}
        return [r["item_id"] for r in tcgplayer.collect(w, set(), {}, {}, [], [])]

    for said in ("Non-foil", "Nonfoil", "not foil"):
        assert taken(f"Vivi FIN #44 {said}") == ["tcg1"], said
    assert taken("Vivi FIN #44 Foil", foil=True) == ["tcg2"]
    assert taken("Vivi FIN #44") == ["tcg1", "tcg2"]  # a want that names no finish takes both


def test_condition_filter_before_page_limit_and_after_read():
    assert set(tcgplayer.BODY["filters"]["term"]["condition"]) == {"Mint", "Near Mint"}
    row = FEED["results"][0]["results"][0]
    mixed = [
        row | {"condition": c, "listingId": i}
        for i, c in enumerate(("Mint", "Near Mint", "Lightly Played", "Damaged", None, "Mint-ish"))
    ]

    def read(rows):
        return tcgplayer.listings(
            1, post=lambda _: {"results": [{"totalResults": len(rows), "results": rows}]}
        )

    assert [r["id"] for r in read(mixed)] == ["tcg0", "tcg1"]
    assert read(mixed[2:]) == []


def test_upgrade_retires_only_ineligible_offers(env):  # noqa: F811
    s, db, _ = env
    db.save_want({"set": "SLD", "who": "Mage: Alpha"})
    db.run("DELETE FROM kv WHERE key='mint_offers_only'")
    for item, title, info in (
        ("111", "Damaged", None),
        ("tcg1", "Mage: Alpha: Near Mint, Foil, sold by B", None),
        ("tcg2", "Mage: Alpha: Played, Foil, sold by A: Near Mint, B", None),
        ("tcg3", "Old name: Print 1: Near Mint, non-foil, sold by A: Played, B", None),
        ("tcg4", "No condition recorded", None),
        ("ct1-1", "CardTrader UK · Mint · A", None),
        ("ct1-2", "CardTrader US · Played · Near Mint · A", None),
        ("ct1-3", "CardTrader UK · Mint · A", '{"condition": "Unspecified"}'),
        ("ct1-4", "CardTrader US · Mint · B", "broken"),
        ("ct1-5", "CardTrader US · Mint · C", '{"condition": "Mint"}'),
    ):
        db.run(
            """INSERT INTO listings (item_id, kind, want_id, title, usd, star, first_seen,
               last_seen, seller_info) VALUES (?, 'raw', 1, ?, 1, '-', '', '', ?)""",
            item,
            title,
            info,
        )
    reopened = DB(s.common.db_path)
    assert {r["item_id"] for r in reopened.all("SELECT item_id FROM listings WHERE active")} == {
        "111",
        "tcg1",
        "tcg3",
        "ct1-1",
        "ct1-5",
    }


def test_listings_stay_on_the_card_and_survive_a_failed_read(env, monkeypatch):  # noqa: F811
    s, db, client = env
    sent = []
    monkeypatch.setattr(sweep.notify, "send", lambda *a, **k: sent.append(a) or "sent")
    db.put("baseline_done", True)
    want = {"set": "SLD", "who": "Snapcaster", "q": "snap psa 10", "rawq": "snap", "nostar": True}
    client.post("/api/import", json={"wants": [want | {"raw_max": 1500, "tcgplayer": 554649}]})
    ebay_raw = {"id": "111", "title": "Snapcaster Mage", "price": "$900.00", "text": "$900.00"}
    feed = tcgplayer.listings(554649, post=lambda _p: FEED)
    live = "SELECT item_id FROM listings WHERE active = 1 AND kind = 'raw' ORDER BY item_id"

    monkeypatch.setattr(tcgplayer, "listings", lambda _p: feed)
    sweep.run(db, s, browser=lambda: FakeBrowser([ebay_raw]))
    assert [r["item_id"] for r in db.all(live)] == ["111", "tcg77"]
    assert db.one("SELECT deal FROM listings WHERE item_id = 'tcg77'")["deal"] == 1
    assert len(sent) == 1 and sent[0][3].endswith("/deal/111/raw")
    assert {r["item_id"] for r in db.all("SELECT * FROM alerts")} == {"111"}
    for show in ("new", "deals", "all"):
        assert "tcg77" not in client.get(f"/?show={show}").text
        assert "tcg77" in client.get(f"/?show={show}&want=1").text
        assert "tcg77" in client.get(f"/?show={show}&want=1&view=cards").text
        feed = client.get(f"/api/v1/deals?show={show}&set=SLD").json()
        assert feed["total"] == feed["counts"]["kind"]["raw"] == 1
        assert [r["item_id"] for r in feed["deals"]] == ["111"]
        assert client.get(f"/api/v1/deals?want=1&show={show}").json()["total"] == 2
    assert client.get("/api/search").json()["wants"][0]["side"] == "1 deal, 1 live"
    digest = summary.gather(db, s)
    assert digest["live"] == 1 and not digest["new_other"]
    assert [r["item_id"] for r in digest["new_raw"]] == ["111"]
    page = client.get("/deal/tcg77/raw").text
    assert "https://www.tcgplayer.com/product/554649" in page and "Open on TCGplayer" in page

    monkeypatch.setattr(tcgplayer, "listings", lambda _p: None)  # the feed is down
    run = sweep.run(db, s, browser=lambda: FakeBrowser([ebay_raw]))
    assert [r["item_id"] for r in db.all(live)] == ["111", "tcg77"]
    assert "Snapcaster (tcg)" in db.one("SELECT failed FROM runs WHERE id = ?", run)["failed"]

    monkeypatch.setattr(tcgplayer, "listings", lambda _p: [])  # sold: eBay's row stays
    sweep.run(db, s, browser=lambda: FakeBrowser([ebay_raw]))
    assert [r["item_id"] for r in db.all(live)] == ["111"]
    assert not summary.gather(db, s)["new_other"]
    assert sweep.match.tcg_product({"tcgplayer": 5, "lang": "japanese"}) is None
    assert not sweep.outcomes.candidates(db, sweep.dt.datetime.now())


def test_card_picker_and_past_alerts_for_both_marketplaces(env):  # noqa: F811
    _, db, client = env
    first = db.save_want({"who": "Alpha", "set": "SLD", "tcgplayer": 123})
    second = db.save_want({"who": "Beta", "set": "FIN"})
    run = db.run("INSERT INTO runs (status) VALUES ('success')")
    now = dt.datetime.now().isoformat()
    for item, wid in (("tcg11", first), ("ct42-1", second), ("222", second)):
        db.run(
            """INSERT INTO listings (item_id, kind, want_id, title, usd, star, deal, first_seen,
               last_seen, last_run) VALUES (?, 'raw', ?, 'Near Mint', 15, '-', 1, ?, ?, ?)""",
            item,
            wid,
            now,
            now,
            run,
        )
    for show in ("deals", "new", "all"):
        home = client.get(f"/?show={show}").text
        assert "Alpha (0)" in home and "Beta (1)" in home
        alpha = client.get(f"/?want={first}&show={show}").text
        assert "Alpha (1)" in alpha and "Beta (1)" in alpha
        beta = client.get(f"/?want={second}&show={show}").text
        assert "Alpha (0)" in beta and "Beta (2)" in beta
    assert "Beta (2)" in client.get(f"/?want={second}&kind=psa").text

    # A run without alerts falls back to the feed. Old alerts retain the exact items sent.
    path = f"/run/{run}"
    page = client.get(path).text
    assert (
        "/deal/222/raw" in page and "/deal/ct42-1/raw" not in page and "/deal/tcg11/raw" not in page
    )
    for item in ("tcg11", "ct42-1"):
        db.run("INSERT INTO run_alerts (run_id, item_id, kind) VALUES (?, ?, 'raw')", run, item)
    db.run("UPDATE listings SET active = 0 WHERE item_id = 'tcg11'")
    page = client.get(path).text
    assert "/deal/ct42-1/raw" in page and "/deal/tcg11/raw" in page and "/deal/222/raw" not in page


def test_a_foil_want_skips_non_foil_printings():
    rows = [
        {
            "id": "tcg1",
            "usd": 5.0,
            "ship": 0.0,
            "foil": False,
            "title": "non-foil, sold by Foil Shop",
        },
        {
            "id": "tcg2",
            "usd": 9.0,
            "ship": 0.0,
            "foil": True,
            "title": "Near Mint, Foil, sold by B",
        },
    ]
    w = {"_id": 1, "who": "Meteorfall", "tcgplayer": 5, "raw_max": 50}
    cache = {tcgplayer.product_url(5): rows}
    got = tcgplayer.collect({**w, "foil": True}, set(), {}, cache, [], [])
    assert [r["item_id"] for r in got] == ["tcg2"]
    assert len(tcgplayer.collect(w, set(), {}, cache, [], [])) == 2


def test_one_alert_for_a_source_that_is_down_for_days(env, monkeypatch):  # noqa: F811
    s, db, client = env
    sent: list[str] = []
    monkeypatch.setattr(notify, "_send", lambda _u, title, *a: sent.append(title) or ("sent", True))
    db.put("baseline_done", True)
    want = {"set": "SLD", "who": "Snapcaster", "q": "snap psa 10", "rawq": "snap", "nostar": True}
    client.post("/api/import", json={"wants": [want | {"raw_max": 1, "tcgplayer": 554649}]})
    ebay_raw = {"id": "111", "title": "Snapcaster Mage", "price": "$900.00", "text": "$900.00"}
    feed = tcgplayer.listings(554649, post=lambda _p: FEED)

    class Down(FakeBrowser):
        def search(self, _url):
            return None

    def day(n, ebay, tcg):
        """The full sweep of one day in January: its coverage, and the alerts it sent."""
        sent.clear()
        monkeypatch.setattr(runs, "now", lambda: f"2026-01-{n:02} 12:00:00")
        monkeypatch.setattr(tcgplayer, "listings", lambda _p: tcg)
        run = sweep.run(db, s, browser=lambda: (FakeBrowser if ebay else Down)([ebay_raw]))
        return runs.coverage(db, run), list(sent)

    ebay_ok, ebay_down = "eBay: ok, 1 listing", "eBay: FAILED (every search failed)"
    tcg_ok, tcg_down = "TCGplayer: ok, 1 listing", "TCGplayer: FAILED (every read failed)"
    third = ["Problem: TCGplayer has failed for 3 days"]
    assert day(1, True, feed) == ([tcg_ok, ebay_ok], [])
    assert db.one("SELECT listings FROM runs")["listings"] == 2

    # eBay down while TCGplayer is read: told at the first sweep, and not again on day three
    assert day(2, False, feed) == ([tcg_ok, ebay_down], ["Problem: the sweep failed"])
    last = db.one("SELECT status, listings FROM runs ORDER BY id DESC LIMIT 1")
    assert (last["status"], last["listings"]) == ("failed", 1)
    for n in (3, 4, 5):
        assert day(n, False, feed) == ([tcg_ok, ebay_down], [])
    assert day(6, True, feed) == ([tcg_ok, ebay_ok], [])

    # TCGplayer down alone: the sweep is good, and the third day says so once
    for n, told in ((7, []), (8, []), (9, third), (10, [])):
        assert day(n, True, None) == ([tcg_down, ebay_ok], told)

    # it works again while eBay is down, so its next three days down are told too
    assert day(11, False, feed) == ([tcg_ok, ebay_down], ["Problem: the sweep failed"])
    for n, told in ((12, []), (13, []), (14, third)):
        assert day(n, True, None) == ([tcg_down, ebay_ok], told)
    assert day(15, True, []) == (["TCGplayer: ok, 0 listings", ebay_ok], [])

    # no want that uses it is no failure
    db.run("UPDATE wants SET spec = json_remove(spec, '$.tcgplayer')")
    assert day(16, True, None) == ([ebay_ok], [])
