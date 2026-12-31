"""Editing one web bid never changes the suggestion for another auction."""

import re
from dataclasses import replace

import pytest
import test_snipes
from fastapi.testclient import TestClient
from sleeper import config, snipes
from sleeper.web import create_app

ITEM = test_snipes.ITEM
PATH = test_snipes.PATH
URL = test_snipes.URL
env = test_snipes.env


def test_snipe_navigation(env):
    def tabs(client):
        nav = client.get("/").text.split('<nav class="tabs"', 1)[1].split("</nav>", 1)[0]
        return re.findall(r">([^<]+)</a>", nav)

    assert tabs(env.client)[:5] == ["Deals", "Wanted", "Snipes", "Owned", "Ended"]
    off = replace(env.s, snipes=config.Snipes(enabled=False))
    hidden = tabs(TestClient(create_app(off, env.db), base_url=URL))
    assert hidden[:4] == ["Deals", "Wanted", "Owned", "Ended"] and "Snipes" not in hidden


@pytest.mark.parametrize(
    "amount,cents",
    [
        ("12.50", 1250),
        ("30", 3000),
        (" 025.1 ", 2510),
        ("30.01", 3001),
        ("34.99", 3499),
        ("35.00", 3500),
        ("35.01", 3501),
        ("250", 25000),
    ],
)
def test_exact_custom_bid(env, amount, cents):
    assert env.post(bid=amount).status_code == 303
    assert env.calls == [(ITEM, cents)]
    assert env.q()["state"] == "scheduled" and env.q()["bid"] == cents
    assert env.client.get("/api/v1" + PATH).json()["reserved"] == (cents + 500) / 100
    assert f"${cents/100:.2f}" in env.notices[-1][0][2]
    assert 'name="bid"' not in env.client.get(PATH).text
    assert env.post(bid="25").status_code == 409 and len(env.calls) == 1


def test_custom_bid_refusals_leave_the_suggestion_and_ticket_alone(env):
    q = env.q()
    for amount in (
        "",
        "0",
        "-2",
        "12.49",
        "20.001",
        "25.",
        ".5",
        "２５",
        "NaN",
        "3e1",
        "1,200",
        "1" * 200,
    ):
        assert env.post(bid=amount).status_code == 409
    wrong = env.post(bid="12.40")
    assert wrong.status_code == 409 and re.search(r'name="bid"\s+value="12.40"', wrong.text)
    assert env.q() == q and not env.calls
    assert env.post("skip", bid="").status_code == 303 and not env.calls


def reserve_other(env):
    env.db.run(
        """INSERT INTO snipes SELECT '123456789013',2,title,?,6500,delivery,median,
               sales,ends,revision,'other','scheduled',1,updated,0,NULL,'',NULL FROM snipes""",
        snipes.printing(env.w | {"who": "Different"}),
    )


def test_other_reservations_do_not_reduce_the_bid_range(env):
    reserve_other(env)
    env.db.run("UPDATE snipes SET bid=12000 WHERE ticket='other'")
    detail = env.client.get(PATH).text
    assert (
        "Enter $12.50 or more" in detail
        and "market limit is $35.00" in detail
        and "$125.00</dd>" in detail
    )
    assert "$125.00</strong> reserved including delivery" in env.client.get("/snipes").text
    terms = env.client.get("/api/v1" + PATH).json()
    assert not terms["reason"] and terms["minimum_bid"] == 12.50 and terms["maximum_bid"] == 35
    assert terms["budget"] is None and terms["reserved"] == 125
    body = {"decision": "approve", "ticket": terms["ticket"], "bid": "35.00"}
    assert env.client.post("/api/v1" + PATH, headers={"Origin": URL}, json=body).status_code == 200
    assert env.calls == [(ITEM, 3500)]
    page = env.client.get("/api/v1/watchlist").json()
    assert page["budget"] is None and page["reserved"] == 165


def test_other_reservation_between_approval_and_submission_does_not_stop_bid(env):
    approved = snipes.decide(env.db, env.s, ITEM, env.q()["ticket"], "approve", "30")
    reserve_other(env)
    snipes.submit(env.db, env.s, approved)
    assert env.q()["state"] == "scheduled" and env.calls == [(ITEM, 3000)]
    with env.db.tx() as c:
        assert snipes.reserved(c)[0] == 10500


def test_old_suggestion_needs_a_new_ticket_even_if_the_amount_is_still_valid(env, monkeypatch):
    with monkeypatch.context() as old:
        old.setattr(snipes.value, "review_bid", snipes.value.snipe_bid)
        env.run()
    assert env.q()["bid"] == 3498
    data = {"ticket": env.q()["ticket"], "decision": "approve"}
    path = "/api/v1" + PATH
    assert env.client.post(path, headers={"Origin": URL}, json=data).status_code == 409
    assert env.post(bid="30.00").status_code == 409
    assert "Approve bid" not in env.client.get(PATH).text
    env.run()
    assert env.q()["bid"] == 3398 and env.q()["ticket"] != data["ticket"]
    assert "$34.98" in env.notices[-2][0][2] and "$33.98" in env.notices[-1][0][2]
    assert env.post(ticket=data["ticket"], bid="30.00").status_code == 409 and not env.calls


def test_changed_suggestion_stops_an_unsubmitted_approval(env, monkeypatch):
    with monkeypatch.context() as old:
        old.setattr(snipes.value, "review_bid", snipes.value.snipe_bid)
        env.run()
        approved = snipes.decide(env.db, env.s, ITEM, env.q()["ticket"], "approve", "30.00")
        assert env.q()["state"] == "checking"
    snipes.submit(env.db, env.s, approved)
    assert env.q()["state"] == "stopped" and not env.calls
    assert env.client.get("/api/v1" + PATH).json()["reserved"] == 0


def test_new_suggestion_preserves_a_previously_scheduled_bid(env, monkeypatch):
    with monkeypatch.context() as old:
        old.setattr(snipes.value, "review_bid", snipes.value.snipe_bid)
        env.run()
        assert env.post().status_code == 303
    env.run()
    terms = env.client.get("/api/v1" + PATH).json()
    assert terms["state"] == "scheduled" and (terms["bid"], terms["reserved"]) == (34.98, 39.98)
    assert env.calls == [(ITEM, 3498)]


def test_suggestion_stays_stable_when_auction_minimum_leaves_little_room(env):
    terms = env.client.get("/api/v1" + PATH).json()
    assert (terms["bid"], terms["maximum_bid"]) == (33.98, 35)
    env.item["currentBidPrice"]["value"] = "33.50"
    env.run()
    fresh = env.client.get("/api/v1" + PATH).json()
    assert fresh["ticket"] != terms["ticket"]
    assert (fresh["minimum_bid"], fresh["bid"], fresh["maximum_bid"]) == (34.50, 34.98, 35)
    assert env.post(ticket=terms["ticket"], bid="34.80").status_code == 409 and not env.calls
    env.item["currentBidPrice"]["value"] = "33.75"
    env.run()
    assert env.q()["ticket"] == fresh["ticket"] and len(env.notices) == 2
    assert env.post(ticket=fresh["ticket"], bid="34.80").status_code == 303
    assert env.calls == [(ITEM, 3480)]


def test_card_ceiling_sets_the_suggestion_not_the_most_that_can_be_bid(env):
    env.db.save_want(env.w | {"max": {"any": 25}}, 1)
    env.run()
    assert env.q()["bid"] <= 2000
    assert env.post(bid="20.01").status_code == 303 and env.calls == [(ITEM, 2001)]


def test_live_price_must_still_allow_the_custom_bid(env):
    env.item["currentBidPrice"]["value"] = "20.00"
    assert env.post(bid="20").status_code == 303
    assert env.q()["state"] == "stopped" and not env.calls


def test_edit_bid_in_chromium(env):
    from playwright.sync_api import sync_playwright

    review = env.client.get(PATH)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(offline=True)
        page.route("**/*", lambda route: route.abort())
        page.set_content(review.text)
        amount = page.get_by_label("Gixen max bid (USD)")
        assert amount.input_value() == "33.98"
        assert page.locator("#total").inner_text() == "$38.98 with delivery"
        assert not page.get_by_label("Approval key").count()
        amount.fill("30")
        page.evaluate("""document.addEventListener("submit", event => {
            event.preventDefault();
            document.body.dataset.submitted = "yes";
        })""")
        amount.press("Enter")
        assert not page.locator("body").get_attribute("data-submitted")
        assert page.locator("#total").inner_text() == "$35.00 with delivery"
        assert page.get_by_role("button", name="Approve bid of $30.00").is_visible()
        up = page.get_by_role("button", name="+1% Increase bid")
        down = page.get_by_role("button", name="−1% Decrease bid")
        up.click()
        assert amount.input_value() == "30.31"
        down.click()
        assert amount.input_value() == "30.00"
        amount.fill("34.87")
        up.click()
        assert amount.input_value() == "35.22"
        assert page.locator("#total").inner_text() == "$40.22 with delivery, above the market limit"
        for _ in range(100):
            up.click()
        assert float(amount.input_value()) > 90 and up.is_enabled()
        for _ in range(101):
            down.click()
        assert amount.input_value() == "34.87"
        amount.fill("9999999.99")
        assert up.is_disabled() and down.is_enabled()
        amount.fill("12.52")
        down.click()
        assert amount.input_value() == "12.51" and down.is_disabled()
        up.click()
        assert amount.input_value() == "12.52"
        up.click()
        amount.fill("30.00")
        down.click()
        assert amount.input_value() == "29.71"
        page.evaluate("window.dispatchEvent(new Event('pageshow'))")
        assert amount.input_value() == "29.71"
        up.click()
        assert amount.input_value() == "30.00"
        down.click()
        amount.evaluate("input => { input.value = '25.00' }")
        page.evaluate("window.dispatchEvent(new Event('pageshow'))")
        assert amount.input_value() == "25.00"
        up.click()
        assert amount.input_value() == "25.26"
        amount.evaluate("input => { input.value = '20.00' }")
        up.click()
        assert amount.input_value() == "20.00"
        assert page.locator("#total").inner_text() == "$25.00 with delivery"
        up.click()
        assert amount.input_value() == "20.21"
        for invalid in ("", "0", "1e1", "30.123", "12.49"):
            amount.fill(invalid)
            assert up.is_disabled() and down.is_disabled()
        assert not page.locator("body").get_attribute("data-submitted")
        assert not amount.evaluate("input => input.checkValidity()")
        assert not page.locator("#total").inner_text()
        approve = page.get_by_role("button", name="Approve bid")
        amount.evaluate("input => { input.value = '24.13' }")
        approve.click()
        assert amount.evaluate("input => input.checkValidity()")
        assert approve.inner_text() == "Approve bid of $24.13"
        amount.evaluate("input => { input.value = '' }")
        approve.click()
        assert approve.inner_text() == "Approve bid" and not page.locator("#total").inner_text()
        assert not page.locator("body").get_attribute("data-submitted")
        browser.close()


@pytest.mark.parametrize("kind", ["raw", "psa"])
def test_manual_bid_needs_confirmation(env, kind):
    env.db.run("DELETE FROM snipes")
    env.db.run("UPDATE listings SET kind=?", kind)
    path = "/api/v1" + PATH
    review = env.client.get(path, params={"manual": kind})
    assert review.status_code == 200, review.text
    terms = review.json()
    assert terms["manual"] and terms["minimum_bid"] and terms["delivery"] == 5
    assert not env.calls and not env.db.one("SELECT 1 FROM snipes")
    data = {"decision": "approve", "bid": "33.41", "ticket": terms["ticket"]}
    assert env.client.post(path, json=data).status_code == 403
    assert (
        env.client.post(path, json=data | {"bid": "0.10"}, headers={"origin": URL}).status_code
        == 409
    )
    assert not env.calls
    result = env.client.post(path, json=data, headers={"origin": URL})
    assert result.status_code == 200, result.text
    assert env.client.get(path).json()["state"] == "scheduled"
    assert env.client.post(path, json=data, headers={"origin": URL}).status_code == 409
    assert env.calls == [(ITEM, 3341)]


def test_manual_bid_rechecks_listing(env):
    env.db.run("DELETE FROM snipes")
    path = "/api/v1" + PATH
    terms = env.client.get(path + "?manual=psa").json()
    env.db.run("UPDATE listings SET ship=20")
    data = {"decision": "approve", "bid": "35", "ticket": terms["ticket"]}
    assert env.client.post(path, json=data, headers={"origin": URL}).status_code == 409
    assert not env.calls and not env.db.one("SELECT 1 FROM snipes")


@pytest.mark.parametrize("kind", ["raw", "psa"])
def test_add_to_gixen_on_the_site_is_reviewed_and_submitted_here(env, kind):
    env.db.run("DELETE FROM snipes")
    env.db.run("UPDATE listings SET kind=?", kind)
    path = f"{PATH}?manual={kind}"
    for page in (f"/deal/{ITEM}/{kind}", "/?show=all"):
        html = env.client.get(page).text
        assert f'href="{path}">Add to Gixen' in html and "autosnipe.php" not in html
    # The phone knows an auction without a proposal by this address.
    phone = env.client.get(f"/api/v1/deals/{ITEM}/{kind}").json()
    assert "gixen.com/autosnipe.php" in phone["gixen_url"]

    review = env.client.get(path)
    assert review.status_code == 200 and review.headers["cache-control"] == "no-store"
    assert f'action="{path}"' in review.text and 'value="skip"' not in review.text
    assert not env.calls and not env.db.one("SELECT 1 FROM snipes")  # opening it reserves nothing
    ticket = re.search(r'name="ticket" value="(manual-[^"]+)"', review.text)[1]
    data = {"decision": "approve", "ticket": ticket, "bid": "33.41"}

    def post(origin=URL, **changes):
        return env.client.post(
            path, data=data | changes, headers={"origin": origin}, follow_redirects=False
        )

    assert post("https://elsewhere.example").status_code == 403
    low = post(bid="0.10")
    assert low.status_code == 409 and re.search(r'name="bid"\s+value="0.10"', low.text)
    assert "below the next minimum" in low.text and ticket in low.text
    assert not env.calls and not env.db.one("SELECT 1 FROM snipes")

    sent = post()
    assert sent.status_code == 303 and sent.headers["location"] == PATH
    assert env.calls == [(ITEM, 3341)] and env.q()["state"] == "scheduled"
    again = post()
    assert again.status_code == 409 and "Scheduled on Gixen" in again.text
    assert "Scheduled on Gixen" in env.client.get(path).text and len(env.calls) == 1


def test_a_changed_auction_is_reviewed_again_on_the_site(env):
    env.db.run("DELETE FROM snipes")
    path = PATH + "?manual=psa"
    ticket = re.search(r'name="ticket" value="([^"]+)"', env.client.get(path).text)[1]
    env.db.run("UPDATE listings SET ship=20")
    data = {"decision": "approve", "ticket": ticket, "bid": "35"}
    changed = env.client.post(path, data=data, headers={"origin": URL})
    assert changed.status_code == 409 and "The auction changed. Review it again." in changed.text
    assert re.search(r'name="bid"\s+value="35"', changed.text) and ticket not in changed.text
    assert "$20.00" in changed.text and not env.calls


def test_a_manual_bid_without_a_market_limit_names_none(env):
    env.db.run("DELETE FROM snipes")
    env.db.run("DELETE FROM sold")
    env.db.save_want({k: v for k, v in env.w.items() if k != "max"}, 1)
    env.db.run("UPDATE listings SET cap=NULL")
    assert env.client.get(f"/api/v1{PATH}?manual=psa").json()["maximum_bid"] is None
    html = env.client.get(PATH + "?manual=psa").text
    assert "or more before delivery." in html and "The market limit is" not in html


def test_an_auction_that_cannot_be_bid_on_here_says_why(env):
    env.db.run("DELETE FROM snipes")
    env.db.run("UPDATE listings SET cur='CAD'")
    refused = env.client.get(PATH + "?manual=psa")
    assert refused.status_code == 409 and "Bidding needs a USD auction" in refused.text
    assert "Approve bid" not in refused.text and "https://www.gixen.com/main/" in refused.text


def test_add_to_gixen_opens_gixen_itself_with_snipes_off(env):
    env.db.run("DELETE FROM snipes")
    off = replace(env.s, snipes=config.Snipes(enabled=False))
    html = TestClient(create_app(off, env.db), base_url=URL).get(f"/deal/{ITEM}/psa").text
    assert f"gixen.com/autosnipe.php?itemid={ITEM}" in html and "?manual=" not in html
