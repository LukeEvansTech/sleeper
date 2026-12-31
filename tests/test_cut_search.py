"""A search cut at its row limit: neither failed nor complete, so it retires nothing."""

import json
import urllib.parse

import pytest
from fastapi.testclient import TestClient
from fieldkit import runs
from sleeper import config, ebay, health, match, sweep
from sleeper.db import DB
from sleeper.ebay_api import BrowseAPI
from sleeper.web import create_app

SLAB = "PSA 10 Vegito BT7-118 SPR Dragon Ball Super"


def item(n, title, usd):
    return {
        "legacyItemId": str(n),
        "title": title,
        "price": {"value": f"{usd:.2f}", "currency": "USD"},
        "buyingOptions": ["FIXED_PRICE"],
        "itemLocation": {"country": "US"},
    }


def lots(count):
    return [item(1000 + i, f"Binder lot {i}", 5) for i in range(count)]


class Page:
    """The one page of results Chromium has open."""

    def __init__(self, market):
        self.rows = [
            {
                "id": x["legacyItemId"],
                "title": x["title"],
                "price": f"${x['price']['value']}",
                "text": x["title"],
                "img": "",
            }
            for x in market[:240]
        ]

    def goto(self, _url, **_kw):
        return type("Response", (), {"status": 200})

    def locator(self, _selector):
        return type("Locator", (), {"count": lambda _self: 0})()

    def wait_for_selector(self, _selector, **_kw):
        return None

    def evaluate(self, _script):
        return self.rows


class Chromium(ebay.Browser):
    def __init__(self, market):
        super().__init__(tries=1, pause=0)
        self.page = Page(market)

    def __enter__(self):
        return self


def browse(market):
    """The real API client, over an eBay that has this market, cheapest first."""

    def http(req):
        if "oauth2/token" in req.full_url:
            return 200, json.dumps({"access_token": "tok", "expires_in": 7200}).encode()
        if "item_summary" not in req.full_url:
            return 404, b"{}"
        at = int(dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(req.full_url).query))["offset"])
        page = {"total": len(market), "itemSummaries": market[at : at + 200]}
        return 200, json.dumps(page).encode()

    return BrowseAPI("id", "secret", tries=1, pause=0, fetch=http)


SOURCES = pytest.mark.parametrize("source, limit", [(browse, 600), (Chromium, 240)])


@pytest.fixture(name="env")
def fixture_env(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    monkeypatch.setattr(sweep.notify, "send", lambda *a, **k: "sent")
    s = config.load()
    db = DB(s.common.db_path)
    db.save_want({"set": "DBS", "who": "Vegito", "q": "vegito psa 10", "max": {"any": 50}})
    return s, db


def swept(env, source, market):
    s, db = env
    return sweep.run(db, s, browser=lambda: source(market))


def live(db):
    return {r["item_id"]: r["usd"] for r in db.all("SELECT * FROM listings WHERE active = 1")}


@SOURCES
def test_a_listing_pushed_past_the_cut_stays_live(env, source, limit):
    _, db = env
    slab = item(1, SLAB, 70)
    swept(env, source, lots(limit - 2) + [slab])
    assert live(db) == {"1": 70}
    swept(env, source, lots(limit) + [slab])
    assert live(db) == {"1": 70}


@SOURCES
def test_a_cut_list_still_stores_what_it_holds(env, source, limit):
    _, db = env
    swept(env, source, [item(1, SLAB, 70)])
    swept(env, source, [item(1, SLAB, 65), item(2, SLAB, 66)] + lots(limit))
    assert live(db) == {"1": 65, "2": 66}


@SOURCES
def test_a_search_under_the_limit_retires_what_it_did_not_find(env, source, limit):
    _, db = env
    swept(env, source, [item(1, SLAB, 70)])
    swept(env, source, lots(limit - 1))
    assert not live(db)


def test_a_list_that_just_fits_the_api_limit_is_complete(env):
    _, db = env
    swept(env, browse, [item(1, SLAB, 70)])
    swept(env, browse, lots(600))
    assert not live(db)


@SOURCES
def test_a_cut_search_is_no_failed_search(env, source, limit):
    _, db = env
    run_id = swept(env, source, [item(1, SLAB, 70)] + lots(limit))
    row = db.one("SELECT status, searches, failed, error FROM runs WHERE id = ?", run_id)
    assert dict(row) == {"status": "success", "searches": 1, "failed": "[]", "error": None}
    assert runs.coverage(db, run_id) == ["eBay: ok, 1 listing"]
    # answered, so the next sweep does not search this want first again
    other = db.save_want({"set": "DBS", "who": "Gogeta", "q": "gogeta psa 10"})
    assert health.longest_waiting(db, db.wants())[0]["_id"] == other


@SOURCES
def test_the_runs_page_lists_a_search_that_is_too_wide(env, source, limit):
    s, db = env
    client = TestClient(create_app(s, db), base_url="http://localhost")
    swept(env, source, lots(limit - 1))
    assert not health.too_wide(db) and "Searches too wide" not in client.get("/runs").text
    swept(env, source, lots(limit + 1))
    [wide] = health.too_wide(db)
    assert (wide["who"], wide["kind"], wide["returned"]) == ("Vegito", "psa", limit)
    page = client.get("/runs").text
    assert "Searches too wide" in page and f"first {limit} results" in page
    swept(env, source, lots(limit - 1))  # the market shrank again
    assert not health.too_wide(db)


def test_the_newest_page_alone_is_not_a_cut_list():
    got = browse(lots(300)).search(match.search_url("psa 10", newest=True))
    assert len(got) == 200 and not got.cut
