"""The quiet alert for a PSA 10 auction at a fair price that ends soon."""

# pylint: disable=redefined-outer-name  # pytest fixtures are injected by name
import datetime as dt
import json

import pytest
from sleeper import config, printings, sweep, value
from sleeper.db import DB
from test_web import ROW, FakeBrowser

WANT = {"set": "FIN", "who": "Vivi", "q": "vivi chocobo psa 10", "nostar": True}
TITLE = "Vivi Chocobo PSA 10"
ITEM, OTHER = "287805947656", "318901898842"
BASE = {**ROW, "title": TITLE, "cur": "USD"}  # as a Browse API row carries it


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    s = config.load()
    db = DB(s.common.db_path)
    db.save_want(WANT | {"max": {"any": 290}})
    db.put("baseline_done", True)
    for i, usd in enumerate((255, 305, 315, 325, 350)):  # enough that a new PSA 10 is no news
        db.run("INSERT INTO sold VALUES (?, 1, 'psa', '-', ?, date('now'), 't')", f"s{i}", usd)
    sent = []
    monkeypatch.setattr(sweep.notify, "send", lambda *a, **k: sent.append((a, k)) or "sent")
    return s, db, sent


def auction(usd=299.99, bids="1 bid", hours=6.0, more=""):
    ends = (dt.datetime.now() + dt.timedelta(hours=hours)).isoformat(timespec="minutes")
    text = f"{TITLE} ${usd} {more} {bids} 6h 4m left"
    return {**BASE, "id": ITEM, "price": f"${usd}", "text": text, "ends": ends}


def shop(usd=381.5):
    return {**BASE, "id": OTHER, "price": f"${usd}", "text": f"{TITLE} ${usd}"}


def run(env, *rows, **more):
    s, db, _ = env
    got = sweep.run(db, s, browser=lambda: FakeBrowser(list(rows)), **more)
    return dict(db.one("SELECT * FROM runs WHERE id = ?", got))


def test_a_fair_auction_over_the_ceiling_is_told_quietly_and_once(env):
    _, db, sent = env
    got = run(env, auction(), shop())
    [(args, kw)] = sent
    assert args[1] == "FAIR PRICE: Vivi PSA 10, next bid $304.99"
    assert args[2] == (
        "delivery not shown · below the $315 sold median (5 sales in 90 days) · "
        "20% under the cheapest Buy It Now ($381.50) · over your ceiling of $290 by $14.99 · "
        "auction 1 bid 6h 4m left"
    )
    assert kw["priority"] == sweep.notify.QUIET
    assert (kw["open"], kw["collapse"]) == (f"deals/{ITEM}/psa", f"{ITEM}/psa")
    assert (got["alerts"], got["deals"], got["new_deals"]) == ("sent", 0, 0)
    assert db.one("SELECT usd FROM alerts WHERE item_id = ?", ITEM)["usd"] == 299.99
    assert not db.all("SELECT * FROM run_alerts")  # the sweep's page lists those as deals
    assert run(env, auction(), shop())["alerts"] == "nothing new"
    assert len(sent) == 1


@pytest.mark.parametrize(
    "rows",
    [
        [auction(hours=9), shop()],  # a later sweep tells of it
        [auction(hours=-0.1), shop()],
        [auction(usd=200), shop()],  # 63% of the median: it will be bid up
        [auction(usd=312), shop()],  # the next bid is over the median
        [auction(more="+$12.00 delivery"), shop()],  # and so is this one with delivery
        [auction(), shop(350)],  # only 13% under the cheapest to buy now
        [auction()],  # nothing to buy now to compare with
        [shop()],
    ],
    ids="later over low dear delivery shop alone none".split(),
)
def test_other_auctions_are_not_told(env, rows):
    s, db, sent = env
    db.save_want(WANT | {"max": {"any": 150}}, 1)  # so that none of them is a deal
    assert s and run(env, *rows)["alerts"] == "nothing new"
    assert not sent


@pytest.mark.parametrize("ceiling,told", [({"any": 0}, 0), ({}, 1), ({"any": 400}, 1)])
def test_only_a_ceiling_of_zero_rules_a_card_out(env, ceiling, told):
    _, db, sent = env
    db.save_want(WANT | {"max": ceiling}, 1)
    run(env, auction(), shop())
    assert len(sent) == told
    assert not told or "over your ceiling" not in sent[0][0][2]


def test_a_browser_search_reads_no_currency(env):
    run(env, auction() | {"cur": ""}, shop() | {"cur": ""})
    assert len(env[2]) == 1


@pytest.mark.parametrize("sales,told", [("g9", 1), ("-", 0)])
def test_a_lower_grade_is_compared_with_its_own(env, sales, told):
    _, db, sent = env
    db.save_want(WANT | {"q": "vivi chocobo psa", "grades": "any", "max": {"g9": 150}}, 1)
    db.run("UPDATE sold SET star = ?", sales)
    nine = [{**r, "title": "Vivi Chocobo PSA 9"} for r in (auction(), shop())]
    run(env, *nine)
    assert [a[1] for a, _ in sent] == ["FAIR PRICE: Vivi PSA 9, next bid $304.99"] * told


def test_a_failed_send_shows_on_the_run_and_is_tried_again(env, monkeypatch):
    _, db, sent = env
    send = sweep.notify.send
    monkeypatch.setattr(sweep.notify, "send", lambda *a, **k: "failed: HTTP 500")
    assert run(env, auction(), shop())["alerts"] == "failed: HTTP 500"
    assert not db.all("SELECT * FROM alerts")
    monkeypatch.setattr(sweep.notify, "send", send)
    run(env, auction(), shop())
    assert len(sent) == 1


def test_no_alert_when_alerts_are_off_or_the_listing_is_already_known(env):
    _, db, sent = env
    run(env, auction(), shop(), notify_on=False)
    db.run("INSERT INTO alerts (item_id, kind, usd) VALUES (?, 'psa', 100)", ITEM)  # told as a deal
    run(env, auction(), shop())
    assert not sent


def test_a_fair_auction_that_becomes_a_deal_is_told_as_one(env):
    _, db, sent = env
    run(env, auction(), shop())
    db.save_want(WANT | {"max": {"any": 500}}, 1)  # the ceiling was raised, as sales went up
    db.run("UPDATE sold SET usd = usd + 150")
    for _ in range(2):
        run(env, auction(302), shop())
    assert [a[1] for a, k in sent if k["collapse"] == f"{ITEM}/psa"] == [
        "FAIR PRICE: Vivi PSA 10, next bid $304.99",
        "GREAT: Vivi PSA 10 $302",
    ]
    assert len(db.all("SELECT * FROM run_alerts WHERE item_id = ?", ITEM)) == 1


@pytest.mark.parametrize("verdict,told", [("differs", 0), ("unwanted", 0), ("match", 1)])
def test_its_photo_is_checked_first(env, monkeypatch, verdict, told):
    _, _, sent = env
    seen = []

    def check(_w, item, *_a):
        seen.append(item)
        return {"verdict": verdict, "score": 0.5, "photo": ""}

    monkeypatch.setattr(sweep.photos, "check", check)
    run(env, auction(), shop())
    assert (seen, len(sent)) == ([ITEM], told)


def test_one_put_back_needs_no_photo_check(env):
    _, db, sent = env
    db.run(
        "INSERT INTO printing_checks (item_id, want_id, basis, other, made) VALUES (?, 1, ?, '', 0)",
        *(ITEM, printings.KEPT),
    )
    for _ in range(2):
        run(env, auction(), shop())
    assert [a[1].split(":")[0] for a, _ in sent] == ["FAIR PRICE"]
    assert db.one("SELECT art FROM listings WHERE item_id = ?", ITEM)["art"] is None


def test_a_wrong_label_holds_it(env):
    s, db, sent = env
    run(env, auction(), shop(), notify_on=False)
    db.run("UPDATE listings SET slab = ? WHERE item_id = ?", json.dumps({"pending": True}), ITEM)
    run(env, auction(), shop())
    assert s and not sent


def test_two_sales_are_too_few_for_a_median():
    few, enough = (value.Comp(315.0, n, "2026-12-03", 255.0, 325.0) for n in (2, 3))
    assert not value.fair_auction(304.99, few, 381.5)
    assert value.fair_auction(304.99, enough, 381.5)
