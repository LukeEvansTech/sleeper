"""The price trend on the listings page of a want: sales over time, kinds kept apart."""

# pylint: disable=unsubscriptable-object

import datetime as dt
import os

import pytest
from fastapi.testclient import TestClient
from pagetext import plain
from sleeper import config, trend
from sleeper.db import DB
from sleeper.web import create_app

TODAY = dt.date.today()


@pytest.fixture
def env(tmp_path, monkeypatch):
    for name in [n for n in os.environ if n.startswith("SLEEPER_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    monkeypatch.setenv("SLEEPER_PUBLIC_URL", "https://sleeper.example")
    s = config.load()
    db = DB(s.common.db_path)
    c = TestClient(create_app(s, db), base_url="https://sleeper.example")
    c.post(
        "/api/import",
        json={"wants": [{"set": "FIN", "who": "Cloud", "q": "c"}, {"set": "FIN", "who": "Tifa"}]},
    )
    return c, db


def sell(db, rows):
    with db.tx() as c:
        c.executemany(
            "INSERT OR IGNORE INTO sold (item_id, want_id, kind, star, usd, date, title) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows,
        )


def ago(days):
    return (TODAY - dt.timedelta(days=days)).isoformat()


def test_the_query_keeps_kinds_and_stars_apart_and_counts_an_item_once(env):
    _, db = env
    sell(
        db,
        [
            ("a", 1, "psa", "-", 400, ago(2), "Cloud PSA 10"),
            ("a", 1, "psa", "-", 999, ago(1), "the same item again"),  # one row per item id
            ("b", 1, "psa", "-", 380, ago(5), "Cloud PSA 10"),
            ("c", 1, "raw", "-", 40, ago(3), "Cloud raw"),
            ("d", 1, "raw", "-", 42, ago(4), "Cloud raw"),
            ("e", 1, "psa", "2", 900, ago(4), "Cloud 2 star"),
            ("f", 2, "psa", "-", 10, ago(4), "Tifa"),  # another want
        ],
    )
    got = trend.panels(db, db.want(1), now=TODAY)
    assert [p["title"] for p in got] == ["PSA 10", "2★ PSA 10", "Raw"]
    psa = got[0]["chart"]
    assert psa["points"] == 4 and len(psa["rows"]) == 2  # 2 sales; the median line is not a row
    assert {r["value"] for r in psa["rows"]} == {"$400", "$380"}
    assert got[1]["chart"] is None and got[1]["text"] == ""  # one sale: no chart, no trend
    assert [p["title"] for p in trend.panels(db, db.want(1), "raw", TODAY)] == ["Raw"]


def test_the_cheapest_live_listing_of_the_same_kind_is_the_level_line(env):
    _, db = env
    sell(db, [("a", 1, "psa", "-", 400, ago(2), "x"), ("b", 1, "psa", "-", 380, ago(5), "x")])
    with db.tx() as c:
        for item, kind, usd, active, auction in (
            ("l1", "psa", 350, 1, 0),
            ("l2", "psa", 300, 0, 0),
            ("l3", "raw", 20, 1, 0),
            ("l4", "psa", 0.99, 1, 1),  # a bid so far is no price
        ):
            c.execute(
                "INSERT INTO listings (item_id, kind, want_id, title, usd, star, first_seen, "
                "last_seen, active, auction) VALUES (?, ?, 1, 't', ?, '-', 'x', 'x', ?, ?)",
                (item, kind, usd, active, auction),
            )
    refs = trend.panels(db, db.want(1), now=TODAY)[0]["chart"]["refs"]
    assert [r["label"] for r in refs] == ["Cheapest listed now $350"]


def test_the_page_draws_a_chart_with_many_sales(env):
    client, db = env
    sell(
        db,
        [
            (f"2060000000{i:02}", 1, "psa", "-", 500 - i * 5, ago(i * 4), f"Cloud sale {i}")
            for i in range(20)
        ],
    )
    page = client.get("/?want=1&show=all").text
    assert "Price trend: PSA 10" in page and '<figure class="chart">' in page
    assert "Median sold price over the last 30 days is $" in plain(page)
    assert "Show the figures" in page and "Cloud sale 7" in page
    # the dot and its row of the figures: an old sale's plain address leads to similar items instead
    assert page.count("https://www.ebay.com/itm/206000000007?nordt=true&amp;orig_cvip=true") == 2
    assert page.index('<figure class="chart">') < page.index(
        "No live listings yet"
    )  # above the table
    assert '<figure class="chart">' not in client.get("/").text  # never on the unfiltered page


def test_one_sale_or_none_says_there_is_not_enough(env):
    client, db = env
    page = client.get("/?want=1").text
    assert "Price trend" in page and "Not enough sales yet to show a trend." in page
    assert "<svg" not in page
    sell(db, [("a", 1, "psa", "-", 400, ago(2), "x")])
    page = client.get("/?want=1&show=all").text
    assert "Price trend: PSA 10" in page and "Not enough sales yet to show a trend." in page
    assert "<svg" not in page and "Median sold price" not in page
