"""The two alerts that do not wait: a PSA 10 under $50, and one of a scarce card."""

import datetime as dt
from dataclasses import replace

import pytest
from sleeper import config, fresh, match, printings, summary, sweep, value
from sleeper.db import DB
from sleeper.ebay_api import BrowseAPI
from test_web import ROW, FakeBrowser

WANTS = [
    {
        "_id": 1,
        "set": "FIN",
        "who": "Aerith",
        "match": "aerith",
        "q": "aerith ancient psa 10",
        "max": {"any": 30},
    },
    {
        "_id": 2,
        "set": "FIN",
        "who": "Zenos",
        "match": "zenos",
        "q": 'zenos (mtg,"final fantasy") psa 10',
    },
]


def slab(item, title, usd, more="Free delivery"):
    return {**ROW, "id": item, "title": title, "price": f"${usd}", "text": f"{title} {more}"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    s = config.load()
    db = DB(s.common.db_path)
    with db.tx() as c:
        for w in WANTS:
            spec = {k: v for k, v in w.items() if k != "_id"} | {"nostar": True}
            c.execute(
                "INSERT INTO wants (id, spec, created) VALUES (?, ?, '2026-01-01 00:00:00')",
                (w["_id"], sweep.json.dumps(spec)),
            )
    db.put("baseline_done", True)
    sent = []
    monkeypatch.setattr(
        sweep.notify, "send", lambda _urls, title, *a, **k: sent.append(title) or "sent"
    )
    return s, db, sent


def run(db, s, *rows, **more):
    sent = sweep.run(db, s, browser=lambda: FakeBrowser(list(rows)), **more)
    assert sent
    return sent


def test_the_sweep_stores_delivery_from_the_row_and_skips_only_the_unreadable_sale(env):
    s, db, _ = env
    title = f"{WANTS[0]['who']} Ancient PSA 10"
    live = [
        {
            **slab("1", title + " free shipping", 70, "+$4.50 delivery"),
            "ship": 4.5,
            "bids": "",
            "time_left": "",
        },
        slab("2", title, 60, "+$3.00 delivery"),
    ]
    sold = [
        slab("3", title, 50, "Sold Feb 30, 2026"),
        slab("4", title, 55, "Sold Feb 28, 2026"),
    ]

    class Search(FakeBrowser):
        def search(self, url):
            return sold if "LH_Sold" in url else self.rows

    run_id = sweep.run(db, replace(s, ebay_sold=True), browser=lambda: Search(live))
    assert db.one("SELECT status FROM runs WHERE id = ?", run_id)["status"] == "success"
    rows = db.all("SELECT item_id, usd, ship FROM listings ORDER BY item_id")
    assert [tuple(r) for r in rows] == [("1", 70, 4.5), ("2", 60, 3)]
    [sale] = db.all("SELECT item_id, date FROM sold")
    assert tuple(sale) == ("4", "2026-02-28")


@pytest.mark.parametrize(
    "more,yes",
    [
        ({}, True),
        ({"usd": 45.0, "ship": 5.0}, False),  # $50 with delivery
        ({"star": "g9"}, False),
        ({"kind": "raw"}, False),
        ({"auction": 1}, False),  # a bid so far, not a price
        ({"usd": 0.0}, False),
    ],
)
def test_a_bargain_is_a_psa_10_to_buy_now_under_fifty(more, yes):
    r = {"kind": "psa", "star": "-", "usd": 40.0, "ship": None, "auction": 0} | more
    assert value.bargain(r) is yes


def test_a_slab_under_fifty_alerts_over_its_ceiling_and_market_once(env):
    s, db, sent = env
    for i in range(3):  # recent sales near $20, so $45 is dear as well as over the $30 ceiling
        db.run("INSERT INTO sold VALUES (?, 1, 'psa', '-', 20, date('now'), 't')", f"s{i}")
    rows = [slab("1", "Aerith Ancient PSA 10", 45), slab("2", "Aerith Ancient PSA 10", 55)]
    run(db, s, *rows)
    assert [t.split(":")[0] for t in sent] == ["UNDER $50"]
    run(db, s, *rows)
    assert len(sent) == 1


def test_the_first_psa_10_of_a_card_alerts_whatever_its_price(env):
    s, db, sent = env
    dear = slab("7", "Zenos MTG PSA 10", 900)
    run(db, s)  # searched, and nothing there
    run(db, s, dear)
    assert [t.split(":")[0] for t in sent] == ["FIRST PSA 10"]
    run(db, s, dear)
    assert len(sent) == 1


def test_new_psa_10s_alert_until_five_of_the_card_have_turned_up(env):
    s, db, sent = env
    run(db, s)
    # sold before: two, of which one was also seen listed, and a lower grade that does not count
    for item, star in (("1", "-"), ("2", "-"), ("3", "g9")):
        db.run("INSERT INTO sold VALUES (?, 2, 'psa', ?, 300, '2026-01-01', 't')", item, star)
    for item in "1456":
        run(db, s, slab(item, "Zenos MTG PSA 10", 900))
    run(db, s, slab("7", "Zenos MTG PSA 10", 900))  # the sixth
    assert [t.split(":")[0] for t in sent] == ["RARE PSA 10"] * 4
    assert fresh.turned_up(db)(db.want(2), "-") == set("124567")


def test_a_listing_counts_for_its_own_print_and_a_sale_once(env):
    s, db, _ = env
    run(db, s, slab("7", "Zenos MTG PSA 10", 900))
    db.run("UPDATE wants SET spec = json_set(spec, '$.family', 1) WHERE id = 2")
    db.run("INSERT INTO sold VALUES ('7', 1, 'psa', '-', 300, '2026-01-01', 't')")
    of = fresh.turned_up(db)
    assert of(db.want(2), "1") == {"7"} and not of(db.want(1), "1")
    assert of(db.want(2), "-", ["7"]) == {"7"}  # new to the listings, but sold before


def test_what_was_listed_before_the_rule_is_not_news(env):
    s, db, sent = env
    old = slab("7", "Zenos MTG PSA 10", 900)
    run(db, s, old, notify_on=False)
    db.put(fresh.START, None)  # as after the update
    run(db, s, old)
    assert not sent
    run(db, s, old, slab("8", "Zenos MTG PSA 10", 950))
    assert len(sent) == 1 and sent[0].endswith("$950")


def test_first_slabs_listed_together_send_one_alert_for_the_cheapest(env):
    s, db, sent = env
    both = [slab("7", "Zenos MTG PSA 10", 900), slab("8", "Zenos MTG PSA 10", 800)]
    run(db, s, *both)
    run(db, s, *both)
    assert len(sent) == 1 and sent[0].endswith("$800")
    other = summary.gather(db, s)["new_other"]
    assert {r["item_id"] for r in other} == {"7", "8"}  # no deal, so the mail still lists it


def test_a_slab_told_at_51_is_told_again_under_fifty_but_not_for_each_cent(env):
    s, db, sent = env
    for usd in (51, 49, 48):
        run(db, s, slab("7", "Zenos MTG PSA 10", usd))
    assert [t.split(":")[0] for t in sent] == ["FIRST PSA 10", "UNDER $50"]


@pytest.mark.parametrize("sales", [0, 5])
def test_a_first_psa_10_is_told_again_once_when_it_becomes_a_deal(env, sales):
    s, db, sent = env
    db.run("UPDATE wants SET spec = json_set(spec, '$.max', json('{\"any\": 850}')) WHERE id = 2")
    run(db, s, slab("7", "Zenos MTG PSA 10", 900))  # over the ceiling
    for i in range(sales):
        db.run("INSERT INTO sold VALUES (?, 2, 'psa', '-', 1000, date('now'), 't')", f"s{i}")
    for usd in (840, 840, 835):  # under it for the first time, but not ten percent off
        run(db, s, slab("7", "Zenos MTG PSA 10", usd))
    assert sent == ["FIRST PSA 10: Zenos PSA 10 $900", "GOOD: Zenos PSA 10 $840 (price drop)"]


def test_an_auction_told_early_is_told_again_when_its_last_hours_make_it_a_deal(env):
    s, db, sent = env
    db.run("UPDATE wants SET spec = json_set(spec, '$.max', json('{\"any\": 850}')) WHERE id = 2")

    def bid(usd, hours):
        ends = (dt.datetime.now() + dt.timedelta(hours=hours)).isoformat(timespec="minutes")
        return slab("7", "Zenos MTG PSA 10", usd, f"3 bids {hours}h left") | {"ends": ends}

    for usd, hours in ((100, 90), (300, 40), (500, 3), (520, 1)):
        run(db, s, bid(usd, hours))
    assert sent == ["FIRST PSA 10: Zenos PSA 10 $100", "GOOD: Zenos PSA 10 $500"]  # no price drop


def test_a_deal_whose_second_alert_failed_is_tried_again(env, monkeypatch):
    s, db, sent = env
    db.run("UPDATE wants SET spec = json_set(spec, '$.max', json('{\"any\": 850}')) WHERE id = 2")
    run(db, s, slab("7", "Zenos MTG PSA 10", 900))
    send = sweep.notify.send
    monkeypatch.setattr(sweep.notify, "send", lambda *a, **k: "failed")
    run(db, s, slab("7", "Zenos MTG PSA 10", 840))
    monkeypatch.setattr(sweep.notify, "send", send)
    run(db, s, slab("7", "Zenos MTG PSA 10", 840))
    assert [t.split(":")[0] for t in sent] == ["FIRST PSA 10", "GOOD"]


def test_a_paused_want_is_not_told_again_of_a_price_it_was_told(env):
    s, db, sent = env
    row = slab("7", "Aerith Ancient PSA 10", 55)
    run(db, s, row)
    assert [t.split(":")[0] for t in sent] == ["FIRST PSA 10"]  # over the ceiling of $30
    db.run("UPDATE wants SET enabled = 0 WHERE id = 1")  # now a bargain is one under $60
    assert not look(env, row)[0]
    run(db, s, row, trigger=fresh.TRIGGER, want_ids=[1])
    assert len(sent) == 1


@pytest.mark.parametrize(
    "read,ok",
    [
        ('{"grader": "PSA", "grade": "10", "lang": "", "sure": true}', True),
        ('{"grader": "NONE", "grade": "", "lang": "", "sure": true}', False),  # a bare card
        ('{"grader": "PSA", "grade": "10", "lang": "", "sure": true, "hold": true}', False),
        ('{"failed": "2026-12-15T09:00:00"}', True),  # an outage must not stop alerts
    ],
)
def test_a_first_psa_10_needs_a_label_with_nothing_wrong(env, read, ok):
    s, db, _ = env
    got = run(db, s, slab("7", "Zenos MTG PSA 10", 900), notify_on=False)
    db.run("UPDATE listings SET slab = ?", read)
    assert fresh.scarce(db, s, got) == ({"7": "first PSA 10"} if ok else {})
    db.run("UPDATE listings SET art = ?", '{"verdict": "unwanted"}')
    assert not fresh.scarce(db, s, got) and not fresh.turned_up(db)(db.want(2), "-")


def test_a_new_wants_first_sweep_sends_none_and_a_card_sold_before_is_not_a_first(env):
    s, db, sent = env
    db.run("UPDATE wants SET created = datetime('now') WHERE id = 2")
    run(db, s, slab("7", "Zenos MTG PSA 10", 900))  # already listed when first searched for
    db.run("INSERT INTO sold VALUES ('s', 1, 'psa', '-', 300, '2026-01-01', 't')")
    run(db, s, slab("9", "Aerith Ancient PSA 10", 400))
    assert [t.split(":")[0] for t in sent] == ["RARE PSA 10"]


def test_a_first_psa_10_whose_alert_failed_is_told_next_time(env, monkeypatch):
    s, db, _ = env
    run(db, s)
    said = []
    monkeypatch.setattr(sweep.notify, "send", lambda *a, **k: said.append(a[1]) or "failed")
    run(db, s, slab("7", "Zenos MTG PSA 10", 900))
    run(db, s, slab("7", "Zenos MTG PSA 10", 900), slab("8", "Zenos MTG PSA 10", 800))
    assert len(said) == 2 and all(t.endswith("$900") for t in said)  # not lost to the cheaper one


class Newest:
    """eBay's answer to the newest-first searches: the same rows to the first, none to the rest."""

    def __init__(self, *rows):
        self.rows, self.urls = list(rows), []

    def search(self, url):
        self.urls.append(url)
        return self.rows if len(self.urls) == 1 else None


def look(env, *rows, tried=None, free=True):
    s, db, _ = env
    started = []
    tried = fresh.Counter() if tried is None else tried

    def start(trigger, ids):
        started.append((trigger, ids))
        return free

    fresh.look(db, s, start, tried, Newest(*rows))
    return started, tried


def test_a_look_sweeps_only_the_wants_of_new_slabs_worth_an_alert(env):
    s, db, _ = env
    run(db, s, slab("1", "Aerith Ancient PSA 10", 200))
    for i in range(4):  # Aerith has turned up five times; Zenos never has
        db.run("INSERT INTO sold VALUES (?, 1, 'psa', '-', 200, '2026-01-01', 't')", f"s{i}")
    started, tried = look(
        env,
        slab("1", "Aerith Ancient PSA 10", 200),  # known
        slab("2", "Aerith Ancient PSA 10", 80),  # not cheap, not scarce
        slab("3", "Aerith PSA 10", 20),  # a search word is missing
        slab("4", "Zenos Final Fantasy PSA 10", 700),  # the first one ever
    )
    assert started == [(fresh.TRIGGER, [2])] and dict(tried) == {"4 700": 1}
    for goes in (1, 1, 0):  # a search may fail: three goes in all
        assert len(look(env, slab("4", "Zenos Final Fantasy PSA 10", 700), tried=tried)[0]) == goes
    # a known listing that drops under $50 is news; a price it had already is not
    assert look(env, slab("1", "Aerith Ancient PSA 10", 49))[0] == [(fresh.TRIGGER, [1])]
    db.run("UPDATE listings SET usd = 49 WHERE item_id = '1'")
    assert not look(env, slab("1", "Aerith Ancient PSA 10", 49))[0]


def test_a_want_paused_until_a_date_is_still_told_of_a_psa_10_under_sixty(env):
    s, db, sent = env
    spec = {
        "set": "PKM",
        "who": "Mew",
        "q": "mew 152 psa 10",
        "nostar": True,
        "resume": "2099-01-01",
    }
    db.run(
        "INSERT INTO wants (id, spec, enabled, created) VALUES (3, ?, 0, '2026-01-01')",
        sweep.json.dumps(spec),
    )
    rows = [slab("7", "Mew 152 PSA 10", 55), slab("8", "Mew 152 PSA 10", 80)]
    # the one at $80 would be the first PSA 10 of a watched card; asleep, only the bargain counts
    assert look(env, *rows)[0] == [(fresh.TRIGGER, [3])]
    run(db, s, *rows, trigger=fresh.TRIGGER, want_ids=[3])
    assert [t.split(":")[0] for t in sent] == ["UNDER $60"]
    assert db.all("SELECT deal FROM listings WHERE item_id = '7'")[0]["deal"] == 1
    # paused with no date counts too; an owned card is told of nothing
    for i, more in ((4, {}), (5, {"resume": "2099-01-01"})):
        db.run(
            "INSERT INTO wants (id, spec, enabled, created) VALUES (?, ?, 0, '2026-01-01')",
            i,
            sweep.json.dumps({"set": "PKM", "who": "x", "q": f"x {i} psa 10"} | more),
        )
    db.run("INSERT INTO owned (want_id, grade) VALUES (5, 'psa10')")
    assert [w["_id"] for w in db.asleep()] == [3, 4]
    live = "SELECT item_id FROM listings WHERE active = 1"
    assert [r["item_id"] for r in db.all(live)] == ["7"]
    assert not look(env, *rows)[0]  # told already
    run(db, s)  # a full sweep does not search it, and what the look left live is retired
    assert not db.all(live) and len(sent) == 1
    # A successful delivery stays settled even after a full sweep retires the listing.
    assert not look(env, *rows)[0]
    run(db, s, *rows, trigger=fresh.TRIGGER, want_ids=[3])
    assert len(sent) == 1  # this one was
    assert (
        value.bargain({"kind": "psa", "star": "-", "auction": 0, "usd": 55.0, "ship": 0}) is False
    )


def test_the_photo_of_a_first_psa_10_over_its_ceiling_is_checked(env, monkeypatch):
    s, db, sent = env
    asked = []
    monkeypatch.setattr(
        sweep.photos,
        "check",
        lambda _w, item, *_a: asked.append(item) or {"verdict": "differs", "score": 1},
    )
    run(db, s, slab("7", "Aerith Ancient PSA 10", 900))
    assert "7" in asked and not sent  # another print: no first PSA 10


@pytest.mark.parametrize("want,told", [(2, 1), (1, 0)])
def test_a_first_psa_10_put_back_on_its_want_needs_no_photo_check(env, want, told):
    s, db, _ = env
    got = run(db, s, slab("7", "Zenos MTG PSA 10", 900), notify_on=False)
    db.run("UPDATE listings SET art = NULL")
    db.run(
        "INSERT INTO printing_checks (item_id, want_id, basis, other, made) VALUES ('7', ?, ?, '', 0)",
        *(want, printings.KEPT),
    )
    assert len(fresh.scarce(db, s, got)) == told


def test_an_old_row_without_a_run_counts_as_seen_before(env):
    s, db, sent = env
    run(db, s, slab("7", "Zenos MTG PSA 10", 900), notify_on=False)
    db.run("UPDATE listings SET first_run = NULL")
    run(db, s, slab("7", "Zenos MTG PSA 10", 900), slab("8", "Zenos MTG PSA 10", 950))
    assert [t.split(":")[0] for t in sent] == ["RARE PSA 10"] and sent[0].endswith("$950")


def test_a_split_prints_sale_counts_only_in_its_own_star_bucket(env):
    _, db, _ = env
    one, two = db.wants()
    db.run("INSERT INTO sold VALUES ('s', 1, 'psa', '1', 300, '2026-01-01', 't')")
    assert fresh.turned_up(db)(one, "2") == {"s"} and not fresh.turned_up(db)(two, "2")
    db.run("UPDATE wants SET spec = json_set(spec, '$.family', 1) WHERE id = 2")
    two = db.want(2)
    assert not fresh.turned_up(db)(two, "2") and fresh.turned_up(db)(two, "1") == {"s"}


def test_a_look_sweeps_a_few_wants_and_leaves_the_rest_for_the_next(env, monkeypatch):
    monkeypatch.setattr(fresh, "WANTS", 1)
    rows = [slab("2", "Aerith Ancient PSA 10", 20), slab("4", "Zenos MTG PSA 10", 700)]
    started, tried = look(env, *rows)
    assert started == [(fresh.TRIGGER, [1])]
    tried.update(["2 20"] * 2)  # swept in vain three times: the other one's turn
    assert look(env, *rows, tried=tried)[0] == [(fresh.TRIGGER, [2])]


def test_a_look_refused_by_a_running_sweep_tries_the_slab_again(env):
    assert not look(env, slab("2", "Aerith Ancient PSA 10", 20), free=False)[1]


def test_a_look_is_skipped_when_the_calls_left_are_for_the_next_sweep(env, monkeypatch):
    assert len(fresh.QUERIES) == fresh.quota.PAGES
    monkeypatch.setattr(fresh.quota, "optional", lambda *_a: False)
    assert not look(env, slab("2", "Aerith Ancient PSA 10", 20))[0]


def test_the_newest_search_asks_for_one_page_newest_first():
    asked = []

    class Api(BrowseAPI):
        def _get(self, path, params, zip_code="", *, market="US"):
            asked.append(params)
            return {"itemSummaries": [{}], "total": 9000}

    Api("i", "s").search(match.search_url("psa 10 pokemon", newest=True))
    assert len(asked) == 1 and asked[0]["sort"] == "newlyListed"
    assert asked[0]["filter"] == "deliveryCountry:US,buyingOptions:{FIXED_PRICE|AUCTION}"
    Api("i", "s").search(match.search_url("psa 10 pokemon", newest=True, under=50))
    assert asked[1]["filter"].endswith("{FIXED_PRICE},price:[..50],priceCurrency:USD")


def test_a_row_that_cannot_be_read_is_skipped_and_the_others_count(env, monkeypatch, caplog):
    s, db, _ = env
    other = slab("2", "Aerith Ancient PSA 10", 60)
    run(db, s, slab("1", "Aerith Ancient PSA 10", 70), other)
    read = match.terms

    def terms(r):
        if r["id"] == "2":
            raise ValueError("no number")
        return read(r)

    monkeypatch.setattr(match, "terms", terms)
    run(db, s, slab("1", "Aerith Ancient PSA 10", 65), other)
    now = {r["item_id"]: (r["usd"], r["active"]) for r in db.all("SELECT * FROM listings")}
    assert now == {"1": (65, 1), "2": (60, 1)}  # the skipped one stays as it was
    assert "listing 2 skipped" in caplog.text and other["title"] not in caplog.text
    last = db.one("SELECT status, failed FROM runs ORDER BY id DESC LIMIT 1")
    assert last["status"] == "success" and "Aerith (psa)" in last["failed"]
    caplog.clear()
    assert look(env, other, slab("4", "Zenos MTG PSA 10", 700))[0] == [(fresh.TRIGGER, [2])]
    assert "listing 2 skipped" in caplog.text


@pytest.mark.parametrize("result", ["failed", "off", "sent"])
def test_paused_delivery_retries_are_separate_from_search_attempts(env, monkeypatch, result):
    s, db, _ = env
    db.run("UPDATE wants SET enabled=0 WHERE id=1")
    row = slab("7", "Aerith Ancient PSA 10", 55)
    tried = fresh.Counter({"7 55": 3})
    attempts = []

    def send(*_a, **_k):
        attempts.append(1)
        return "failed" if len(attempts) == 1 else result

    monkeypatch.setattr(sweep.notify, "send", send)
    for total in (1, 2, 3):
        run(db, s, row, trigger=fresh.TRIGGER, want_ids=[1])
        if total == 1:
            assert look(env, row, tried=tried, free=False)[0]
            assert tried == {"7 55": 3}
        if total == 2:
            run(db, s)
        again = total == 1 or (total == 2 and result == "failed")
        assert bool(look(env, row, tried=tried)[0]) == again
    assert len(attempts) == (3 if result == "failed" else 2)
    assert bool(db.one("SELECT 1 FROM alerts WHERE item_id='7'")) == (result == "sent")


def test_paused_repeat_uses_total_and_the_wants_own_boundary(env):
    s, db, sent = env
    db.run("UPDATE wants SET enabled=0 WHERE id=1")
    db.run("INSERT INTO alerts (item_id,kind,usd) VALUES ('7','psa',61)")
    run(db, s, slab("7", "Aerith Ancient PSA 10", 59), trigger=fresh.TRIGGER, want_ids=[1])
    assert len(sent) == 1 and sent[0].startswith("UNDER $60")
    item = {"kind": "psa", "deal": True, "star": "-", "auction": False, "usd": 59, "ship": 1}
    assert not fresh.due(item, {"_enabled": False}, 61)
    assert not fresh.due({**item, "ship": 0}, {"_enabled": True}, 61)
    assert fresh.due({**item, "usd": 53}, {"_enabled": False}, 61)


def test_a_new_total_gets_a_fresh_delivery_budget_for_a_paused_listing(env, monkeypatch):
    s, db, _ = env
    db.run("UPDATE wants SET enabled=0 WHERE id=1")
    monkeypatch.setattr(sweep.notify, "send", lambda *a, **k: "failed")
    row = slab("7", "Aerith Ancient PSA 10", 55)
    for _ in range(fresh.MAX_FAILURES):
        run(db, s, row, trigger=fresh.TRIGGER, want_ids=[1])
    assert not look(env, row)[0]
    cheaper = slab("7", "Aerith Ancient PSA 10", 54)
    assert look(env, cheaper)[0] == [(fresh.TRIGGER, [1])]
    run(db, s, cheaper, trigger=fresh.TRIGGER, want_ids=[1])
    assert db.one("SELECT failures FROM paused_deliveries WHERE item_id='7' AND cents=5400")[0] == 1

    assert not look(env, row)[0]  # a return to the old price cannot restart the budget


def test_the_same_paused_listing_shares_a_budget_across_wants_and_shipping(env):
    _, db, _ = env
    db.run("UPDATE wants SET enabled=0 WHERE id=1")
    listing = {"item_id": "7", "want_id": 2, "usd": 51, "ship": 4}
    for _ in range(fresh.MAX_FAILURES):
        fresh.delivered(db, listing, "failed")
    assert not fresh.can_retry(db, {**listing, "want_id": 1, "usd": 55, "ship": 0})
    assert not look(env, slab("7", "Aerith Ancient PSA 10", 55))[0]
