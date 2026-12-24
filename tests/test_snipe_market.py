"""Pricing evidence is the same at review, approval and submission."""

import datetime as dt
import re
from dataclasses import replace
from types import SimpleNamespace

import pytest
import test_snipes
from fastapi.testclient import TestClient
from sleeper import config, snipes
from sleeper.web import create_app

env = test_snipes.env
PATH = test_snipes.PATH
API = "/api/v1" + PATH
ITEM = test_snipes.ITEM


def refresh(e):
    run = e.db.one("SELECT last_run FROM listings WHERE item_id=?", ITEM)["last_run"]
    snipes.update(e.db, e.s, run)


def offer(e, item, price, ship):
    e.db.run(
        """INSERT INTO listings(item_id,kind,want_id,title,usd,ship,star,cur,first_seen,last_seen)
           SELECT ?,kind,want_id,title,?,?,star,cur,first_seen,last_seen FROM listings
           WHERE item_id=?""",
        item,
        price,
        ship,
        ITEM,
    )


def sale(e, item, price, age, today=None):
    date = (today or dt.date.today()) - dt.timedelta(days=age)
    e.db.run("INSERT INTO sold VALUES(?,1,'psa','-',?,?,'Example')", item, price, date.isoformat())


def test_default_recent_median_and_fallback(env, monkeypatch):
    monkeypatch.setenv("SLEEPER_SNIPE_PERCENT", "82")
    assert config.Snipes().percent == 82
    monkeypatch.delenv("SLEEPER_SNIPE_PERCENT")
    now = dt.datetime.now()
    clock = SimpleNamespace(datetime=SimpleNamespace(now=lambda: now), timedelta=dt.timedelta)
    monkeypatch.setattr(snipes.snipe_market, "dt", clock)
    percent = config.Snipes().percent
    assert percent == 85
    env.s = replace(env.s, snipes=replace(env.s.snipes, percent=percent))
    env.client = TestClient(create_app(env.s, env.db), base_url=test_snipes.URL)
    env.db.run("DELETE FROM sold")
    for n, age in enumerate((0, 8, 29, 30, 89, 90, -1)):
        sale(env, str(300000000000 + n), [42, 44, 40, 60, 80, 99, 99][n], age, now.date())
    refresh(env)
    q = env.client.get(API).json()
    m = q["market"]
    assert (q["median"], q["sales"]) == (44, 5)
    assert (m["median"], m["days"], m["sales"]) == (42, 30, 3)
    assert [x["price"] for x in m["recent"]] == [42, 44, 40]
    assert (q["bid"], q["maximum_bid"], q["delivered"]) == (29.79, 30.70, 34.79)
    assert "85% of the 30-day median" in m["explanation"]
    assert "about 3% room" in m["explanation"]
    assert "30-day median $42.00 from 3 sales" in env.client.get(f"/snipes?review={ITEM}").text
    assert not m["offers"] and m["cheapest"] is None
    assert "No matching Buy It Now" in env.client.get(PATH).text
    env.db.run("DELETE FROM sold WHERE usd=40")
    refresh(env)
    m = env.client.get(API).json()["market"]
    assert (m["median"], m["days"], m["sales"]) == (52, 90, 4)
    assert "Fewer than three" in env.client.get(PATH).text
    assert not env.calls


def test_buy_now_compares_delivered_totals_and_rotates_ticket(env):
    old = env.q()["ticket"]
    offer(env, "400000000001", 38, 30)
    offer(env, "400000000002", 51, 1)
    offer(env, "400000000003", 20, None)
    offer(env, "400000000004", 59, 0)
    assert env.post().status_code == 409
    refresh(env)
    q = env.client.get(API).json()
    assert q["ticket"] != old and not q["reason"]
    assert q["maximum_bid"] == 21 and q["bid"] == 20.38
    m = q["market"]
    assert m["cheapest"] == 52 and m["offer_count"] == 4
    assert [x["delivered"] for x in m["offers"]] == [52, 59, 68, None]
    assert "50% of the lowest Buy It Now" in m["explanation"]
    assert f'href="{PATH}">Details' in env.client.get("/snipes").text
    html = env.client.get(PATH).text
    assert "Current comparison" not in html
    assert "Last sold" in html and "$52.00" in html and "Delivery unknown" in html
    assert "https://www.ebay.com/itm/400000000002" in html
    approved = snipes.decide(env.db, env.s, ITEM, q["ticket"], "approve", "21.00")
    offer(env, "400000000005", 48, 0)
    snipes.submit(env.db, env.s, approved)
    assert env.q()["state"] == "stopped" and not env.calls


@pytest.mark.parametrize(
    "change",
    [
        "active=0",
        "auction=1",
        "kind='raw'",
        "star='g9'",
        "star='2'",
        "cur='GBP'",
        "last_seen='2001-01-01'",
        "ends='2001-01-01'",
        "changed_photo=1",
        """art='{"verdict":"differs"}'""",
        """art='{"verdict":"unwanted","off":1}'""",
        """slab='{"hold":true}'""",
        """slab='{"sure":true,"grade":"9","grader":"PSA"}'""",
        "title='Different card'",
        "ship=-1",
    ],
)
def test_unrelated_or_stale_offers_do_not_change_approval(env, change):
    offer(env, "400000000001", 25, 2)
    env.db.run(f"UPDATE listings SET {change} WHERE item_id='400000000001'")
    q = env.client.get(API).json()
    assert not q["reason"] and q["market"]["offers"] == [] and q["maximum_bid"] == 35


def test_blocked_duplicate_or_wrong_grade_sales_do_not_qualify(env):
    env.db.run("DELETE FROM sold")
    sale(env, "400000000001", 60, 1)
    sale(env, "v1|400000000001|0", 60, 1)
    sale(env, "400000000002", 65, 2)
    sale(env, "400000000003", 90, 3)
    env.db.run("UPDATE sold SET star='g9' WHERE usd=65")
    env.db.run("INSERT INTO blocked(item_id,reason) VALUES('400000000003','wrong card')")
    q = env.client.get(API).json()
    assert q["reason"] and q["market"]["sales"] == 1
    assert not q["market"]["explanation"]
    assert env.post().status_code == 409 and not env.calls


def test_offer_age_and_changed_market_invalidate_a_pending_bid(env):
    offer(env, "400000000001", 52, 0)
    refresh(env)
    ticket = env.q()["ticket"]
    past = (dt.datetime.now() - dt.timedelta(hours=25)).isoformat(timespec="seconds")
    env.db.run("UPDATE listings SET last_seen=? WHERE NOT auction", past)
    q = env.client.get(API).json()
    assert "market" in q["reason"] and q["market"]["cheapest"] is None
    assert env.post(ticket=ticket).status_code == 409 and not env.calls
    refresh(env)
    assert env.q()["ticket"] != ticket
    assert not env.client.get(API).json()["reason"]


def test_scheduled_bid_is_distinct_from_current_prices(env):
    assert env.post().status_code == 303
    offer(env, "400000000001", 32, 0)
    q = env.client.get(API).json()
    assert q["market"]["cheapest"] == 32 and not q["market"]["explanation"]
    assert q["bid"] == 33.98 and q["state"] == "scheduled"
    assert "Current comparison" in env.client.get(PATH).text
    env.db.run("DELETE FROM listings")
    assert env.client.get(API).json()["market"] is None


@pytest.mark.parametrize("ceiling", [45, 50, 60, 65.27, 70, 80])
def test_card_ceiling_includes_delivery_even_above_old_cap(env, ceiling):
    env.db.save_want(env.w | {"max": {"any": ceiling}}, 1)
    env.db.run("UPDATE sold SET usd=140")
    refresh(env)
    q = env.client.get(API).json()
    assert q["maximum_bid"] == round(min(ceiling, 70) - 5, 2)
    assert ("card ceiling" in q["market"]["explanation"]) == (ceiling < 70)


def test_market_pricing_and_exact_approval_above_both_former_limits(env, monkeypatch):
    monkeypatch.setenv("SLEEPER_SNIPE_MAX_USD", "50")
    monkeypatch.setenv("SLEEPER_SNIPE_BUDGET_USD", "100")
    opts = config.Snipes(enabled=True, username="test", password="fictional")
    env.s = replace(env.s, snipes=opts)
    env.client = TestClient(create_app(env.s, env.db), base_url=test_snipes.URL)
    env.db.save_want(env.w | {"max": {}}, 1)
    env.db.run("UPDATE sold SET usd=300")
    offer(env, "400000000001", 257, 3)
    refresh(env)
    q = env.client.get(API).json()
    assert not q["reason"] and q["market"]["cheapest"] == 260
    assert "85% of the lowest Buy It Now" in q["market"]["explanation"]
    assert (q["bid"], q["maximum_bid"], q["delivered"]) == (209.69, 216, 214.69)
    assert "market limit is $216.00" in env.client.get(PATH).text
    headers = {"Origin": test_snipes.URL}
    body = {"decision": "approve", "ticket": q["ticket"], "bid": "216.01"}
    assert env.client.post(API, headers=headers, json=body).status_code == 200
    assert env.calls == [(ITEM, 21601)]
    assert env.client.get(API).json()["reserved"] == 221.01


@pytest.mark.parametrize("approved", [False, True])
def test_removing_the_cap_only_reprices_pending_bids(env, monkeypatch, approved):
    env.db.run("UPDATE sold SET usd=160")
    read = snipes.snipe_market.read
    with monkeypatch.context() as old:
        # Recreate a proposal whose delivered amount was capped at $50.
        old.setattr(snipes.snipe_market, "read", lambda *args: read(*args) | {"limit": 5000})
        refresh(env)
        ticket = env.q()["ticket"]
        assert env.q()["bid"] == 4368
        if approved:
            assert env.post().status_code == 303

    if not approved:
        assert env.post(ticket=ticket).status_code == 409
    refresh(env)
    if approved:
        assert env.q()["state"] == "scheduled" and env.q()["bid"] == 4368
        assert env.q()["ticket"] == ticket and env.calls == [(ITEM, 4368)]
    else:
        assert env.q()["state"] == "review" and env.q()["bid"] == 5339
        assert env.q()["ticket"] != ticket
        assert env.post(ticket=ticket).status_code == 409 and not env.calls


def test_an_offered_auction_stays_after_its_price_passes_the_limit(env):
    env.item["currentBidPrice"]["value"] = "40.00"
    env.run()
    q = env.client.get(API).json()
    assert q["state"] == "review" and not q["reason"] and len(env.notices) == 1
    assert (q["minimum_bid"], q["maximum_bid"]) == (41, 35)
    queue = env.client.get(f"/snipes?review={ITEM}").text
    assert "No suggested bid" in queue and "Suggested" not in queue
    assert re.search(r'name="bid"\s+value="41.00"', queue)
    assert "None. The next bid is <b>$41.00</b>" in env.client.get(PATH).text
    deal = env.client.get(f"/deal/{ITEM}/psa").text
    assert "Needs approval" in deal and "Needs approval · $" not in deal
    (row,) = env.client.get("/api/v1/watchlist").json()["snipes"]
    assert (row["bid"], row["next_bid"]) == (34.98, 41) and q["next_bid"] == 41
    # A further rise keeps the ticket and sends nothing.
    env.item["currentBidPrice"]["value"] = "44.00"
    env.run()
    assert env.q()["ticket"] == q["ticket"] and len(env.notices) == 1
    assert env.post(bid="44.99").status_code == 409 and not env.calls
    assert env.post(bid="60").status_code == 303 and env.calls == [(ITEM, 6000)]


def test_an_auction_first_seen_past_the_limit_is_not_offered(env):
    env.db.run("DELETE FROM snipes")
    env.item["currentBidPrice"]["value"] = "40.00"
    env.run()
    assert not env.db.one("SELECT 1 FROM snipes") and len(env.notices) == 1


def test_an_unreadable_sweep_does_not_lose_an_auction_past_the_limit(env):
    env.item["currentBidPrice"]["value"] = "40.00"
    env.run()
    shipping = env.item.pop("shippingOptions")
    env.run()
    assert env.q()["state"] == "expired"
    env.item["shippingOptions"] = shipping
    env.run()
    assert env.q()["state"] == "review" and len(env.notices) == 1


def test_an_unsent_alert_is_sent_with_the_next_bid_past_the_limit(env):
    env.db.run("UPDATE snipes SET notified=0")
    env.item["currentBidPrice"]["value"] = "40.00"
    env.run()
    assert len(env.notices) == 2 and env.q()["notified"]
    text = env.notices[-1][0][2]
    assert "No suggested bid: next bid $41.00, $46.00 with delivery" in text


def test_a_stopped_bid_can_be_tried_again_past_the_limit(env):
    env.db.run("UPDATE snipes SET state='stopped',notified=1")
    env.item["currentBidPrice"]["value"] = "40.00"
    env.run()
    assert env.q()["state"] == "review" and len(env.notices) == 1


def test_a_price_past_the_limit_needs_a_sweep_before_approval(env):
    env.db.run("UPDATE listings SET usd=40 WHERE item_id=?", ITEM)
    q = env.client.get(API).json()
    assert q["reason"] and q["minimum_bid"] is None and q["maximum_bid"] is None
    assert "Approve bid" not in env.client.get(PATH).text
    assert env.post().status_code == 409 and not env.calls


def test_sibling_prints_share_sold_prices_but_not_offers(env):
    sibling = env.db.save_want(env.w | {"family": 1, "who": "Vegito alternate"})
    offer(env, "400000000001", 22, 0)
    env.db.run("UPDATE listings SET want_id=? WHERE NOT auction", sibling)
    m = env.client.get(API).json()["market"]
    assert m["cheapest"] is None and m["sales"] == 3


def test_market_change_does_not_revive_skipped_auction(env):
    assert env.post("skip").status_code == 303
    sale(env, "400000000001", 46, 1)
    offer(env, "400000000002", 46, 2)
    refresh(env)
    assert env.q()["state"] == "skipped" and len(env.notices) == 1
    assert not env.calls
