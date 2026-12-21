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
        "35.01",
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
    wrong = env.post(bid="35.50")
    assert wrong.status_code == 409 and re.search(r'name="bid"\s+value="35.50"', wrong.text)
    assert env.q() == q and not env.calls
    assert env.post("skip", bid="").status_code == 303 and not env.calls


def reserve_other(env):
    env.db.run(
        """INSERT INTO snipes SELECT '123456789013',2,title,?,6500,delivery,median,
               sales,ends,revision,'other','scheduled',1,updated,0 FROM snipes""",
        snipes.printing(env.w | {"who": "Different"}),
    )


def test_lower_bid_can_fit_the_remaining_budget(env):
    reserve_other(env)
    assert "Enter $12.50 to $25.00" in env.client.get(PATH).text
    terms = env.client.get("/api/v1" + PATH).json()
    assert not terms["reason"] and terms["minimum_bid"] == 12.50 and terms["maximum_bid"] == 25
    body = {"decision": "approve", "ticket": env.q()["ticket"]}
    assert env.client.post("/api/v1" + PATH, headers={"Origin": URL}, json=body).status_code == 409
    body["bid"] = " 25.00 "
    assert env.post(bid="25.01").status_code == 409
    assert env.client.post("/api/v1" + PATH, headers={"Origin": URL}, json=body).status_code == 200
    assert env.calls == [(ITEM, 2500)]
    with env.db.tx() as c:
        assert snipes.reserved(c)[0] == 10000


def test_recheck_budget_before_submission(env):
    approved = snipes.decide(env.db, env.s, ITEM, env.q()["ticket"], "approve", "30")
    reserve_other(env)
    snipes.submit(env.db, env.s, approved)
    assert env.q()["state"] == "stopped" and not env.calls


def test_no_room_for_the_next_bid(env):
    reserve_other(env)
    env.db.run("UPDATE snipes SET bid=8000 WHERE ticket='other'")
    page = env.client.get(PATH).text
    assert "exceed the budget" in page and "Approve bid" not in page
    assert env.post(bid="12.50").status_code == 409 and not env.calls


def test_custom_bid_obeys_card_ceiling_including_delivery(env):
    env.db.save_want(env.w | {"max": {"any": 25}}, 1)
    env.run()
    assert env.post(bid="20.01").status_code == 409 and not env.calls
    assert env.post(bid="20").status_code == 303 and env.calls == [(ITEM, 2000)]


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
        assert amount.input_value() == "34.98"
        assert page.locator("#total").inner_text() == "$39.98 with delivery"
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
        amount.fill("35.01")
        assert not amount.evaluate("input => input.checkValidity()")
        assert not page.locator("#total").inner_text()
        browser.close()
