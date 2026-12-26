"""eBay's search cards as rows, read by Chromium from synthetic HTML. No traffic to eBay."""

import datetime as dt

import pytest
from playwright.sync_api import sync_playwright
from sleeper import ebay, match

CARD = """<li class="s-card" data-listingid="{id}"><img src="https://img.example/{id}.jpg">
<div role="heading" class="s-card__title"><span>{title}</span>
<span>Opens in a new window or tab</span></div>
<div>Pre-Owned</div><span class="s-card__price">$30.00</span>{terms}</li>"""
AUCTION = "<div>3 bids</div><div>1d 4h left</div><div>+$4.50 delivery</div>"


def card(item: str, title: str, terms: str = AUCTION) -> str:
    return CARD.format(id=item, title=title, terms=terms)


def read(*cards: str) -> dict[str, dict]:
    """The rows the browser reads from these cards, by item ID."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.context.set_offline(True)
        page.set_content(f"<ul>{''.join(cards)}</ul>")
        got = {r["id"]: r for r in page.evaluate(ebay.EXTRACT)}
        browser.close()
    return got


@pytest.mark.usefixtures("require_chromium")
def test_terms_come_from_the_card_without_its_title():
    name = "PSA 10 Vegito BT7-118"
    odd = [
        f"{name} free shipping",
        f"{name} New listing free shipping 9 bids 2d left",
        f"New listing {name} +$1.00 delivery",
        f"{name}&#xFEFF;free delivery",
    ]
    got = read(
        card("1", name),
        *(card(str(n), title) for n, title in enumerate(odd, 2)),
        card("8", f"{name} free shipping", terms=""),
        card("9", "Shop on eBay"),
    )
    assert list(got) == ["1", "2", "3", "4", "5", "8"]
    span = dt.timedelta(days=1, hours=4)
    for item in "12345":
        assert match.terms(got[item]) == (4.5, "3 bids", "1d 4h left", span), item
    assert match.terms(got["8"]) == (None, "", "", None)
    plain = got["1"]
    assert plain["title"] == name and plain["price"] == "$30.00"
    assert plain["img"] == "https://img.example/1.jpg"
    # the title filters still read the whole card
    assert plain["text"].startswith(name) and "Pre-Owned" in plain["text"]
    assert name not in plain["rest"] and "Pre-Owned" in plain["rest"]


@pytest.mark.usefixtures("require_chromium")
def test_a_sale_is_dated_by_its_card_and_not_by_its_title():
    title = "PSA 10 Vegito BT7-118 New listing Sold Jan 2, 2020"
    row = read(card("1", title, "<div>Sold Dec 20, 2026</div>"))["1"]
    assert match.sold_date(match.card_text(row), "2026-12-26") == "2026-12-20"


def test_a_row_uses_its_text_without_the_title_when_it_has_one():
    title = "PSA 10 Vegito BT7-118"
    r = {"id": "1", "title": title, "price": "$30.00", "text": f"{title} Free delivery"}
    assert match.terms(r)[0] == 0.0
    assert match.terms({**r, "rest": "$30.00 +$4.50 delivery"})[0] == 4.5
