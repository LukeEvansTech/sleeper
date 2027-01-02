"""Market reports keep evidence distinct from the deals ledger and refuse stale reviews."""

import datetime as dt
import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from fieldkit import net, runs
from sleeper import catalogue_quota, config, ebay_api, market, match
from sleeper import report_sources as sources
from sleeper import reports, sweep
from sleeper.db import DB
from sleeper.web import create_app

NOW = dt.date(2026, 12, 18)
SPEC = {"who": "Magikarp 203/193 · Paldea Evolved", "set": "PKM", "q": "magikarp 203 psa 10"}
ITEM = "198833750892"
ID = "pi_39842"


@pytest.fixture(name="env")
def fixture_reports(monkeypatch, tmp_path):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    monkeypatch.setenv("SLEEPER_PUBLIC_URL", "https://sleeper.example")
    monkeypatch.setattr(sources, "today", lambda: NOW)
    s = config.load()
    db = DB(s.common.db_path)
    wid = db.save_want(SPEC)
    with db.tx() as c:
        DB.own(c, wid, "PSA 10")
    w = db.want(wid)
    client = TestClient(create_app(s, db), base_url="https://sleeper.example")
    return db, w, client, s


def sale(item=ITEM, **kw):
    return {
        "url": "https://www.ebay.com/itm/card/" + item + "?ref=1",
        "status": "counted",
        "platform": "eBay",
        "grader": "PSA",
        "grade": "10",
        "outlier": False,
        "price_usd": 140,
        "sale_type": "marketplace",
        "title": "Magikarp #203 PSA 10",
        "date": "2026-12-17",
        "sale_id": "ps_1",
    } | kw


def ledger_sale(db, item, price=100, age=0, kind="psa", star="-", wid=1):
    db.run(
        "INSERT INTO sold VALUES(?,?,?,?,?,?,?)",
        str(item),
        wid,
        kind,
        star,
        price,
        (NOW - dt.timedelta(days=age)).isoformat(),
        "sale",
    )


def fake_data(monkeypatch, rows=None):
    calls = []

    def respond(url):
        path = url.split("/api/")[-1]
        calls.append(path)
        common = {
            "currency": "USD",
            "name": "Magikarp #203",
            "pokeinvest_id": ID,
            "tcgplayer_id": 497606,
            "set_name": "Paldea Evolved",
        }
        if path.startswith("search?"):
            result = {
                "cards": [
                    {
                        "id": ID,
                        "type": "card",
                        "name": "Magikarp",
                        "set": "Paldea Evolved",
                        "page_url": sources.PI_HOST + "/card/example",
                    }
                ]
            }
        elif path.startswith("prices/"):
            result = common | {
                "graded": [
                    {
                        "grade": "10",
                        "grader": "PSA",
                        "median_usd": 125,
                        "basis": "median",
                        "sales": 7,
                        "newest_sale": {"date": "2026-12-14"},
                    }
                ],
                "population": {"psa_10": 120, "psa_total": 500, "psa_last_updated": "2026-12-14"},
            }
        elif path.startswith("population-history/"):
            result = common | {
                "grader": "PSA",
                "points": [{"date": "2026-12-01", "psa_10": 90, "total": 470}],
            }
        elif path.startswith("sales/"):
            result = common | {"sales": rows or [sale()]}
        else:
            raise AssertionError(path)
        body = json.dumps(result).encode()
        return net.Response(200, {}, body, len(body), 1, 0)

    monkeypatch.setattr(sources.catalogue, "request", respond)
    return calls


def test_report_statistics():
    rows = [
        {"date": (NOW - dt.timedelta(days=d)).isoformat(), "item_id": str(i), "usd": v}
        for i, (d, v) in enumerate(
            [
                (0, 100),
                (6, 200),
                (7, 50),
                (13, 100),
                (14, 30),
                (29, 60),
                (30, 90),
                (89, 60),
                (90, 110),
                (179, 10),
                (180, 900),
                (-1, 999),
                (1, -2),
                (0, "NaN"),
            ]
        )
    ]
    result = market.stats(rows, NOW)
    assert result["windows"][7] == {"count": 2, "prior": 2, "change": 1, "median": 150}
    assert result["windows"][30]["change"] is None
    assert result["count"] == 8 and result["confidence"] == "Strong"
    assert result["age"] == 0 and result["windows"][90]["prior"] == 2
    assert market.stats([], NOW)["age"] is None
    assert market.stats(rows[6:8], NOW)["confidence"] == "Limited"


def test_movement_pop_and_grading(env):
    db, w, c, s = env
    for n in range(7):
        ledger_sale(db, n + 1, 200, n)
    ledger_sale(db, 8, 29, kind="raw")
    ledger_sale(db, 9, 4000, star="2")
    ledger_sale(db, 10, 500, star="g9")
    db.save_want(SPEC | {"psa_pop": {"total": 40, "gems": 20}}, 1)
    w = db.want(1)
    assert w
    data = reports.detail(db, s, w, "")
    assert data["stats"]["count"] == 7 and data["raw"]["median"] == 29
    assert data["model"]["rate"] == 0.5
    assert data["model"]["net"] == pytest.approx(84 - 29 - s.grading_fee - s.grading_ship)
    assert market.grading(s, {"gems": 0, "total": 20}, 0.5, 29, 200)["roi"] == -1
    assert market.grading(s, {"gems": 1, "total": 2}, 0.25, 29, 200)["rate"] == 0.25
    assert market.grading(s, None, None, 29, 200)["net"] is None
    assert c.get("/reports/1?raw=nan").status_code == 400
    page = c.get("/reports/1?raw=25")
    assert page.status_code == 200 and "Five-sale median" in page.text
    assert "Estimated net" in page.text
    assert "Magikarp" in c.get("/reports?q=paldea").text
    assert "Magikarp" not in c.get("/reports?scope=wants").text
    assert c.get("/reports/9223372036854775808").status_code == 404


def test_the_sales_table_names_its_numbers_on_a_phone(env):
    """A phone hides the heads, so each cell after the first carries its own."""
    db, _w, c, _s = env
    ledger_sale(db, 1, 200)
    table = c.get("/reports/1").text.split("<th>Period</th>")[1].split("</table>")[0]
    heads = ["Sales", "Median", "Previous sales", "Change"]
    assert re.findall("<th>(.*?)</th>", table) == heads
    rows = table.split("<tbody>")[1].split("<tr>")[1:]
    assert rows
    for row in rows:
        assert re.findall('<td data-label="(.*?)">', row) == heads and row.count("<td") == 5


@pytest.mark.parametrize(
    ("grade", "spec", "star", "family"),
    [
        ("Raw", SPEC, "-", 1),
        (
            "Raw x2",
            {"who": "Rei", "set": "EVA", "family": 88, "cards": "UE15BT/EVA-1-005_p1 SR★★"},
            "2",
            88,
        ),
    ],
)
def test_raw_reports_use_only_matching_ungraded_sales(env, grade, spec, star, family):
    db, _, client, s = env
    db.save_want(spec, 1)
    with db.tx() as c:
        DB.own(c, 1, grade)
    for item, age, price in [(1, 1, 30), (2, 2, 50), (3, 8, 15), (4, 9, 25)]:
        ledger_sale(db, item, price, age, kind="raw", star=star, wid=family)
    ledger_sale(db, 5, 999, kind="raw", star="1", wid=family)
    ledger_sale(db, 6, 200, star=star, wid=family)
    w = db.want(1)
    assert w
    holding = market.overview(db, NOW, owned=True)[0]
    detail = reports.detail(
        db, replace(s, ebay_client_id="example", ebay_client_secret="example"), w, ""
    )
    for stats in (holding["stats"], detail["stats"]):
        assert stats["count"] == 4 and stats["median"] == 27.5 and stats["age"] == 1
        assert stats["windows"][7]["change"] == 1
    assert detail["price"] == 27.5 and detail["expected"] == 200
    assert not detail["can_sales"] and not detail["can_compare"]
    assert "+100.0%" in client.get("/reports").text
    assert "+100.0%" in client.get("/reports/1").text


def test_ebay_identity_and_conflicts(env):
    db, w, _, _ = env
    for token in (
        ITEM,
        "v1|" + ITEM + "|0",
        "https://ebay.co.uk/itm/" + ITEM,
        "https://www.ebay.com/itm/title/" + ITEM + "?a=1",
    ):
        assert match.ebay_id(token) == ITEM
    for token in [
        "ps_123",
        "https://notebay.com/itm/" + ITEM,
        "https://ebay.com.evil.local/itm/" + ITEM,
        "",
        "bad|123|0",
    ]:
        assert not match.ebay_id(token)
    incoming = SPEC | {"kind": "psa", "usd": 50, "star": "-", "date": "2026-12-01", "title": "card"}
    assert (
        sweep.import_sold(db, {"v1|" + ITEM + "|0": incoming, ITEM: incoming, "ps_1": incoming})
        == 1
    )
    assert sweep.import_sold(db, {"https://www.ebay.co.uk/itm/" + ITEM: incoming}) == 0
    market.save(db, w, market.PI, {"id": ID})
    found = sources.eligible(w, "PSA 10", sale())
    assert found
    assert sources.accept(db, w, ID, "PSA 10", [found]) == 0
    assert len(market.sales(market.ledger(db), w, "psa", "-")) == 1


@pytest.mark.parametrize(
    "fields",
    [
        {"platform": "Goldin"},
        {"status": "held"},
        {"price_usd": 0},
        {"outlier": True},
        {"title": "card PSA 9"},
        {"grade": "9"},
        {"grader": "CGC"},
        {"url": None},
        {"title": "lot of 7 PSA 10"},
        {"date": "2999-01-02"},
        {"sale_type": "best_offer"},
        {"title": "Japanese PSA 10"},
    ],
)
def test_unusable_sale(fields):
    assert sources.eligible(SPEC, "PSA 10", sale(**fields)) is None


def test_pokemon_review_and_overlap(env, monkeypatch):
    db, w, c, _ = env
    calls = fake_data(
        monkeypatch, [sale(), sale(), sale("123456789011"), sale("123456789011", price_usd=700)]
    )
    base = "/reports/1/"

    def post(action, **kw):
        return c.post(base + action, data={"stamp": market.identity(w), **kw})

    assert "Match printing" in post("poke").text
    assert "Review match" in c.get("/reports?review=1").text
    assert "Could not verify" in post("poke", product="pi_123").text
    assert not market.evidence(db, w)[market.PI].get("id")
    assert "Review eBay sales" in post("poke", product=ID).text
    assert "Review eBay sales" in post("poke").text
    assert "+30 PSA 10s" in post("history").text
    assert len(calls) == 3
    preview = post("sales")
    assert preview.text.count('name="items"') == 1 and "3 duplicate" in preview.text
    assert not db.all("SELECT * FROM report_sales")
    token = re.findall('name="token" value="([^"]+)"', preview.text)[0]
    assert post("accept", token=token, items="123456789123").status_code == 400
    assert "1 new sale" in post("accept", token=token, items=ITEM).text
    assert post("accept", token=token, items=ITEM).status_code == 409
    assert market.sales(market.ledger(db), w, "psa", "-")[0]["usd"] == 140
    assert not db.all("SELECT * FROM sold")
    ledger_sale(db, ITEM, 135)
    assert [r["usd"] for r in market.sales(market.ledger(db), w, "psa", "-")] == [135]
    assert "Find matches" in post("disconnect").text
    assert not db.all("SELECT * FROM report_sales")
    assert db.one("SELECT count(*) FROM sold")[0] == 1


def test_stale_and_concurrent(env, monkeypatch):
    db, w, c, _ = env
    fake_data(monkeypatch)
    sources.refresh(db, w)
    sources.refresh(db, w, ID)
    rows, _ = sources.candidates(db, w, ID, "PSA 10")
    with ThreadPoolExecutor(max_workers=3) as pool:
        adds = list(pool.map(lambda _: sources.accept(db, w, ID, "PSA 10", rows), range(3)))
    assert sum(adds) == 1
    db.save_want(SPEC | {"pokemon_finish": "Reverse Holo"}, 1)
    assert c.post("/reports/1/poke", data={"stamp": market.identity(w)}).status_code == 409
    with pytest.raises(ValueError):
        sources.accept(db, w, ID, "PSA 10", rows)
    assert not market.sales(market.ledger(db), db.want(1), "psa", "-")


def test_fx_checks_dates_and_currencies(env, monkeypatch):
    db, _, _, _ = env

    def response(data):
        body = json.dumps([data]).encode()
        monkeypatch.setattr(
            sources.catalogue, "request", lambda url: net.Response(200, {}, body, len(body), 1, 0)
        )

    rate = {"base": "USD", "quote": "GBP", "date": "2026-12-17", "rate": 0.77}
    response(rate | {"quote": "EUR"})
    with pytest.raises(ValueError):
        sources.exchange(db)
    response(rate)
    assert sources.exchange(db)["rate"] == 0.77
    monkeypatch.setattr(sources, "today", lambda: dt.date(2026, 12, 27))
    assert not sources.fx(db)


def test_native_markets_only(env, monkeypatch):
    db, w, _, s = env

    def listing(region, ccy):
        return {
            "itemId": "v1|" + ITEM + "|0",
            "itemLocation": {"country": region},
            "price": {"value": "99.95", "currency": ccy},
            "title": "Magikarp 203 PSA 10",
            "buyingOptions": ["FIXED_PRICE"],
        }

    uk = listing("GB", "GBP")
    us = listing("US", "USD") | {"itemId": "v1|198833750891|0"}
    assert not sources.domestic(
        w, "GB", [us, uk | {"buyingOptions": ["AUCTION"]}, uk | {"title": "PSA 9"}], set()
    )
    assert not sources.domestic(w, "GB", [uk], {ITEM})
    calls = []

    def regional(_self, _query, region):
        calls.append(region)
        return [us, uk]

    monkeypatch.setattr(ebay_api.BrowseAPI, "regional", regional)
    monkeypatch.setattr(sources.quota, "left", lambda *_: (5000, ""))
    s = replace(s, ebay_client_id="example", ebay_client_secret="example")
    sources.compare(db, w, s)
    sources.compare(db, w, s)
    assert calls == ["GB", "US"]
    assert not db.all("SELECT * FROM sold")
    assert market.evidence(db, w)["eBay"]["GB"][0]["price"] == 99.95


def test_pacing_and_scheduled_review(env, monkeypatch):
    db, w, _, _ = env
    calls = fake_data(monkeypatch)
    sources.hourly(db)
    sources.hourly(db)
    assert len(calls) == 1
    assert market.evidence(db, w)[market.PI]["choices"]
    for _ in range(3):
        catalogue_quota.reserve(db, "pokeinvest")
    with pytest.raises(catalogue_quota.Limited):
        catalogue_quota.reserve(DB(db.path), "pokeinvest")


def test_arena_one_product_and_finish_only(env, monkeypatch):
    db, _, _, _ = env
    wid = db.save_want({"set": "EVA", "who": "Rei", "cards": "UE15BT/EVA-1-005_p1 SR★★"})
    w = db.want(wid)
    product = {
        "productId": 9,
        "name": "Rei",
        "extendedData": [
            {"name": "Number", "value": "UE15BT/EVA-1-005"},
            {"name": "Rarity", "value": "SR**"},
        ],
    }
    items = [product, product]

    def feed(_group, part):
        return (
            items
            if part == "products"
            else [{"productId": 9, "marketPrice": 123, "subTypeName": "Foil"}]
        )

    monkeypatch.setattr(sources, "group_rows", feed)
    sources.arena(db, [w])
    assert market.evidence(db, w) == {}
    items.pop()
    sources.arena(db, [w])
    assert market.evidence(db, w)[sources.UA]["price"] == 123
    assert not db.all("SELECT * FROM sold")


def test_region_headers_and_no_fallback():
    requests = []

    def get(req):
        if "/token" in req.full_url:
            return 200, b'{"access_token":"example","expires_in":3600}'
        requests.append((req.get_header("X-ebay-c-marketplace-id"), req.full_url))
        return 200, b'{"itemSummaries":[]}'

    api = ebay_api.BrowseAPI("example", "example", tries=1, fetch=get)
    assert api.regional("example", "GB") == []
    assert api.regional("example", "US") == []
    assert [r[0] for r in requests] == ["EBAY_GB", "EBAY_US"]
    assert "itemLocationCountry%3AGB" in requests[0][1]
    assert "deliveryCountry%3AUS" in requests[1][1]


def test_daily_history_and_print_buckets(env, monkeypatch):
    db, _, c, s = env
    wid = db.save_want(
        {
            "who": "Rei",
            "set": "EVA",
            "family": 88,
            "cards": "UE15BT/EVA-1-005_p1 SR★★",
            "psa_pop": {"total": 42, "gems": 10},
        }
    )
    ledger_sale(db, ITEM, wid=88, star="2")
    ledger_sale(db, "100000000001", wid=88, star="1")
    ledger_sale(db, "100000000002", wid=88, star="g9s2")
    market.snapshot(db, NOW)
    market.snapshot(db, NOW)
    w = db.want(wid)
    assert w
    d = reports.detail(db, s, w, "")
    assert d["stats"]["count"] == 1 and len(d["extras"]) == 2
    assert len(d["history"]) == 1
    assert d["model"]["rate"] == pytest.approx(10 / 42)
    monkeypatch.setattr(sources, "exchange", lambda *_: (_ for _ in ()).throw(ValueError()))
    monkeypatch.setattr(sources, "arena", lambda *_: None)
    sources.daily(db)
    assert not sources.health(db)["Frankfurter"]["ok"]
    assert sources.health(db)["TCGCSV"]["ok"]
    assert c.get("/reports?scope=wants").status_code == 200


def test_budget_refusal_pauses_provider(env, monkeypatch):
    db, w, c, _ = env
    monkeypatch.setattr(
        sources.catalogue,
        "request",
        lambda _: net.Response(429, {"retry-after": "7200"}, b"", 0, 1, 0),
    )
    with pytest.raises(ValueError):
        sources.refresh(db, w)
    assert catalogue_quota.status(db, "pokeinvest").ready == 0
    assert catalogue_quota.status(db, "justtcg").ready == 8
    response = c.post("/reports/1/poke", data={"stamp": market.identity(w)})
    assert response.status_code == 429
    assert int(response.headers["retry-after"]) > 7000


def test_compare_insufficient_quota(env, monkeypatch):
    db, w, _, s = env
    monkeypatch.setattr(sources.quota, "left", lambda *_: (1, ""))
    with pytest.raises(ValueError):
        sources.compare(db, w, replace(s, ebay_client_id="example", ebay_client_secret="example"))
    assert not market.evidence(db, w)


def test_magic_prices_separate_finishes(env, monkeypatch):
    db, _, c, _ = env
    w = db.want(db.save_want({"set": "FIN", "who": "Magic FIN #12"}))
    assert w
    card = {
        "collector_number": "12",
        "set": "fin",
        "name": "Magic",
        "lang": "en",
        "prices": {"usd": "24", "usd_foil": "60", "usd_etched": None},
    }
    monkeypatch.setattr(sources.catalogue, "fetch", lambda *_: card)
    sources.magic(db, w)
    assert len(market.evidence(db, w)["Scryfall"]["quotes"]) == 2
    assert "Foil" in c.get("/reports/2").text
    card["set"] = "tla"
    with pytest.raises(ValueError):
        sources.magic(db, w)


def test_approval_skips_blocked_sale(env):
    db, w, _, _ = env
    market.save(db, w, market.PI, {"id": ID})
    row = sources.eligible(w, "PSA 10", sale())
    assert row
    db.run("INSERT INTO blocked(item_id, reason) VALUES(?,?)", ITEM, "wrong printing")
    assert sources.accept(db, w, ID, "PSA 10", [row]) == 0
    assert not db.all("SELECT * FROM report_sales")


def test_disconnected_while_fetching(env, monkeypatch):
    db, w, _, _ = env
    fake_data(monkeypatch)
    sources.refresh(db, w)
    sources.refresh(db, w, ID)
    previous = market.evidence(db, w)[market.PI]
    sources.disconnect(db, w)
    with pytest.raises(ValueError, match="report changed|Report changed"):
        market.save(db, w, market.PI, {"id": ID}, previous=previous)
    with pytest.raises(ValueError, match="report changed|Report changed"):
        sources.history(db, w, ID)
    assert market.evidence(db, w)[market.PI]["paused"]
    assert not db.all("SELECT * FROM report_pop")


def test_report_health_is_separate_from_sweeps(env, monkeypatch):
    db, _, _, s = env
    sent = []
    monkeypatch.setattr(
        sources.notify, "_send", lambda *_a, **_k: sent.append(True) or ("sent", True)
    )

    def fail():
        raise ValueError("sensitive details")

    for day in range(4):
        stamp = f"2026-01-0{day+1} 09:00:00"
        monkeypatch.setattr(runs, "now", lambda t=stamp: t)
        sources.scheduled(db, s, {"Failed provider": fail})
        assert len(sent) == int(day >= 2)
    assert not db.all("SELECT * FROM runs")
    assert not db.all("SELECT * FROM report_run_sources WHERE error!='ValueError'")
    assert not sources.health(db)["Failed provider"]["ok"]


def test_sales_for_manual_review_respect_a_denied_finish():
    want = {"who": "Tidus FIC #213 Surge Foil", "set": "FIN"}
    assert sources.eligible(want, "PSA 10", sale(title="Tidus Surge Foil PSA 10"))
    assert not sources.eligible(want, "PSA 10", sale(title="Tidus Non-Surge Foil PSA 10"))
