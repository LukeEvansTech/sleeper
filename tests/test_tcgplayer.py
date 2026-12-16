"""TCGplayer listings join the raw listings of a want, and a failed read never retires them."""

from fieldkit import notify, runs
from sleeper import sweep, tcgplayer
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


def test_listings_alert_and_survive_a_failed_read(env, monkeypatch):  # noqa: F811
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
    assert any("on TCGplayer" in a[2] for a in sent)
    page = client.get("/deal/tcg77/raw").text
    assert "https://www.tcgplayer.com/product/554649" in page and "Open on TCGplayer" in page

    monkeypatch.setattr(tcgplayer, "listings", lambda _p: None)  # the feed is down
    run = sweep.run(db, s, browser=lambda: FakeBrowser([ebay_raw]))
    assert [r["item_id"] for r in db.all(live)] == ["111", "tcg77"]
    assert "Snapcaster (tcg)" in db.one("SELECT failed FROM runs WHERE id = ?", run)["failed"]

    monkeypatch.setattr(tcgplayer, "listings", lambda _p: [])  # sold: eBay's row stays
    sweep.run(db, s, browser=lambda: FakeBrowser([ebay_raw]))
    assert [r["item_id"] for r in db.all(live)] == ["111"]
    assert sweep.match.tcg_product({"tcgplayer": 5, "lang": "japanese"}) is None
    assert not sweep.outcomes.candidates(db, sweep.dt.datetime.now())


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
