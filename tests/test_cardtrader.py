"""Read-only CardTrader offers on individual cards, worldwide."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from fieldkit import net
from PIL import Image
from sleeper import cardtrader as ct
from sleeper import (
    catalogue,
    config,
    fresh,
    market,
    outcomes,
    report_sources,
    summary,
    sweep,
    wantform,
)
from sleeper.db import DB
from sleeper.web import create_app
from test_web import FakeBrowser

CARD = {
    "set": "FIN",
    "who": "Ishgard, the Holy See FIN #310 Borderless",
    "q": "ishgard psa 10",
    "foil": True,
}
BLUEPRINT = {
    "id": 327,
    "expansion_id": 8,
    "name": "Ishgard, the Holy See // Faith & Grief",
    "version": "Borderless",
    "fixed_properties": {"collector_number": "0310"},
    "tcg_player_id": 123,
    "card_market_ids": [456],
}
OFFER = {
    "blueprint_id": 327,
    "name_en": "Ishgard",
    "id": 1,
    "quantity": 2,
    "graded": False,
    "properties_hash": {"condition": "Near Mint", "mtg_language": "en", "mtg_foil": True},
    "user": {"username": "seller <1>", "country_code": "GB", "can_sell_via_hub": True},
    "price": {"currency": "USD", "cents": 135},
}


@pytest.fixture(name="env")
def fixture_cardtrader(monkeypatch, tmp_path):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    monkeypatch.setenv("SLEEPER_PUBLIC_URL", "https://sleeper.example")
    monkeypatch.setenv("SLEEPER_CARDTRADER_TOKEN", "  sample-credential  ")
    settings = config.load()
    db = DB(settings.common.db_path)
    w = db.want(db.save_want(CARD))
    calls = []
    responses = {
        "expansions": [
            {"code": "cfin", "game_id": 1, "id": 8},
            {"code": "cfin", "game_id": 5, "id": 500},
        ],
        "blueprints/export": [BLUEPRINT],
        "marketplace/products": {
            "327": [
                OFFER,
                OFFER
                | {"id": 2, "properties_hash": OFFER["properties_hash"] | {"mtg_foil": False}},
            ]
        },
    }

    def request(method, url, **kwargs):
        assert method == "GET" and url.startswith(ct.API)
        assert kwargs["bearer"] == "sample-credential"
        path = url.removeprefix(ct.API)
        calls.append((path, kwargs["params"]))
        body = responses[path]
        if isinstance(body, int):
            return net.Response(body, {"retry-after": "300"}, b"", 0, 1, 0)
        return net.Response(200, {}, json.dumps(body).encode(), 0, 1, 0)

    monkeypatch.setattr(net, "request", request)
    monkeypatch.setattr(ct.time, "sleep", lambda _: None)
    return db, settings, w, calls, responses


def test_on_demand_and_cached_views(env):
    db, s, w, calls, _ = env
    client = TestClient(create_app(s, db), base_url="https://sleeper.example")
    path = "/reports/1"
    assert "sample-credential" not in repr(s)
    assert "Check CardTrader offers" in client.get(path).text
    assert client.post(path + "/cardtrader", data={"stamp": "stale"}).status_code == 409
    assert not calls
    page = client.post(path + "/cardtrader", data={"stamp": market.identity(w)})
    assert page.status_code == 200
    assert "seller &lt;1&gt;" in page.text and "USD 1.35" in page.text
    assert "www.cardtrader.com/en/cards/327" in page.text
    assert "Non-foil" not in page.text
    assert "sample-credential" not in page.text
    want_page = client.get("/?want=1").text
    assert "#cardtrader" in want_page and "USD 1.35" in want_page
    api = client.get("/api/v1/deals?want=1&show=all").json()
    assert api["total"] == 0 and [r["id"] for r in api["cardtrader"]["rows"]] == [1]
    assert api["cardtrader"]["rows"][0]["zero"]
    assert not db.all("SELECT * FROM listings") and not db.all("SELECT * FROM sold")
    ct.daily(db, s)
    assert calls == [
        ("expansions", {}),
        ("blueprints/export", {"expansion_id": 8}),
        ("marketplace/products", {"blueprint_id": 327, "language": "en"}),
    ]


def test_no_token_and_foreign_cards_are_off(env):
    db, s, w, calls, _ = env
    off = replace(s, cardtrader_token="")
    client = TestClient(create_app(off, db), base_url="https://sleeper.example")
    assert "CardTrader" not in client.get("/reports/1").text
    assert (
        client.post("/reports/1/cardtrader", data={"stamp": market.identity(w)}).status_code == 400
    )
    assert ct.view(db, s, w | {"lang": "japanese"}) is None
    with pytest.raises(ValueError):
        ct.refresh(db, s, w | {"lang": "japanese"})
    assert not calls


def test_manual_blueprint_and_edit(env):
    db, s, w, calls, _ = env
    manual = w | {"cardtrader": 327}
    ct.refresh(db, s, manual)
    assert ct.view(db, s, manual)["rows"]
    assert not ct.view(db, s, manual | {"cardtrader": 328}).get("rows")
    assert not ct.view(db, s, w).get("rows")
    assert [c[0] for c in calls] == ["marketplace/products"]
    with pytest.raises(wantform.FormError):
        wantform.spec_from_form({"extra": '{"cardtrader":true}'})


def test_ambiguous_or_conflicting_identifiers(env):
    db, s, w, calls, responses = env
    responses["blueprints/export"].append(BLUEPRINT | {"id": 222, "tcg_player_id": 222})
    ct.refresh(db, s, w)
    assert ct.view(db, s, w)["unmatched"]
    assert ct.resolve(db, s.cardtrader_token, w | {"tcgplayer": 123, "cardmarket": 777}) is None
    linked = w | {"tcgplayer": 123, "cardmarket": 456}
    assert ct.resolve(db, s.cardtrader_token, linked)["id"] == 327
    assert len(calls) == 2


def test_cached_across_finishes_and_restarts(env):
    db, s, w, calls, _ = env
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda spec: ct.refresh(db, s, spec), [w, w | {"foil": False}]))
    assert len(calls) == 3
    reopened = DB(s.common.db_path)
    assert len(ct.view(reopened, s, w | {"foil": False})["rows"]) == 2
    assert len(ct.view(reopened, s, w)["rows"]) == 1
    assert "rows" not in ct.view(reopened, s, w | {"who": "Another printing"})


def test_failed_read_preserves_snapshot_and_explicit_empty_replaces_it(env):
    db, s, w, _, responses = env
    ct.refresh(db, s, w)
    feed = "ct:offers:327"
    old = catalogue.recall(db, feed)
    old["checked"] = int(time.time()) - ct.STALE_AFTER
    catalogue.remember(db, feed, old)
    for bad in ({}, {"327": None}, {"327": [OFFER | {"blueprint_id": 777}]}, 500):
        responses["marketplace/products"] = bad
        with pytest.raises((KeyError, ValueError, RuntimeError)):
            ct.refresh(db, s, w)
        assert ct.view(db, s, w)["stale"] and ct.view(db, s, w)["rows"]
    responses["marketplace/products"] = {"327": []}
    ct.refresh(db, s, w)
    assert ct.view(db, s, w)["rows"] == [] and not ct.view(db, s, w)["stale"]


def test_refusal_stops_batch_and_records_report_failure(env, monkeypatch):
    db, s, _, calls, responses = env
    db.save_want(CARD | {"cardtrader": 513})
    responses["marketplace/products"] = 429
    monkeypatch.setattr(report_sources, "exchange", lambda _: None)
    monkeypatch.setattr(report_sources, "arena", lambda *_: None)
    report_sources.daily(db, s)
    assert not report_sources.health(db)[ct.SOURCE]["ok"]
    assert not db.all("SELECT * FROM runs")
    assert db.get("cardtrader.pause", 0) > time.time() + 290
    with pytest.raises(RuntimeError):
        ct.daily(db, s)
    assert len(calls) == 3


def test_graded_language_price_and_exclusions():
    def prop(**kw):
        return OFFER | {"properties_hash": OFFER["properties_hash"] | kw}

    rows = ct.offers(
        {
            "327": [
                OFFER | {"graded": True, "description": "PSA - 9"},
                OFFER | {"graded": True, "description": "PSA 10.0"},
                OFFER | {"graded": True, "description": "PSA 9 or PSA 10"},
                OFFER
                | {"description": "potential PSA 10", "price": {"cents": 75, "currency": "GBP"}},
                OFFER | {"quantity": 0},
                prop(signed=True),
                prop(altered=True),
                prop(mtg_language="jp"),
            ]
        },
        327,
    )
    assert [(r["kind"], r["currency"]) for r in rows] == [
        ("Raw", "GBP"),
        ("PSA 9", "USD"),
        ("PSA 10", "USD"),
        ("Graded", "USD"),
    ]


def test_games_and_variants():
    assert ct.target({"set": "EVA", "cards": "UE15BT/EVA-1-013_p1 SR★★"}) == (
        21,
        "ue15bt",
        "ue15bt-013★★",
    )
    assert ct.target({"set": "FMA", "cards": "013"}) == (21, "ue09bt", "ue09bt-013★")
    assert ct.target({"set": "FMA", "cards": "013, 022"}) is None
    assert ct.target({"set": "FIN", "who": "Cloud FIC #042"}) == (1, "fic", "42")
    pkm = {"set": "PKM", "who": "Charizard ex 199/165 · 151", "pokemon_finish": "Reverse Holofoil"}
    assert ct.target(pkm) == (5, "151", "199")
    assert ct.keep(pkm, {"reverse": True, "first_edition": False})
    assert not ct.keep(pkm, {"reverse": False, "first_edition": False})
    assert not ct.keep({"who": "Cloud FIN #42 Non-foil"}, {"foil": True})


def test_pokemon_edition_checked_on_blueprint_and_individual_offers(env):
    db, s, _, calls, responses = env
    first = {"set": "PKM", "who": "Charizard 4/102 1st Edition · Base Set"}
    regular = {"set": "PKM", "who": "Charizard 4/102 · Base Set"}
    responses["expansions"] = [{"id": 8, "code": "bs", "name": "Base Set", "game_id": 5}]
    card = BLUEPRINT | {
        "name": "Charizard",
        "version": "Holo Rare | 4/102",
        "fixed_properties": {"collector_number": "004"},
    }
    responses["blueprints/export"] = [card]
    assert ct.resolve(db, s.cardtrader_token, first) is None
    assert ct.resolve(db, s.cardtrader_token, regular)["id"] == 327
    db.run("DELETE FROM catalogue_cache WHERE key = 'ct:set:8'")
    prop = {"name": "first_edition", "possible_values": [True, False]}
    responses["blueprints/export"] = [card | {"editable_properties": [prop]}]
    props = {"pokemon_language": "en", "condition": "Near Mint", "pokemon_reverse": False}
    responses["marketplace/products"] = {
        "327": [
            OFFER | {"id": 11, "properties_hash": props | {"first_edition": True}},
            OFFER | {"id": 12, "properties_hash": props | {"first_edition": False}},
            OFFER | {"id": 13, "properties_hash": props},
        ]
    }
    for w, expected in ((first, 11), (regular, 12), (first | {"cardtrader": 327}, 11)):
        ct.refresh(db, s, w)
        assert [r["id"] for r in ct.view(db, s, w)["rows"]] == [expected]
        assert ct.view(db, s, w)["unverified"] == 1
    assert sum(path == "marketplace/products" for path, _ in calls) == 1
    assert not ct.matches(first, {"version": "Unlimited", "editions": True})
    assert not ct.matches(regular, {"version": "1st Edition", "editions": True})


@pytest.mark.parametrize("fail_at", ["expansions", "blueprints/export", "marketplace/products"])
def test_mapping_survives_failed_recheck_until_offers_expire(env, monkeypatch, fail_at):
    db, s, w, _, responses = env
    start = int(time.time())
    now = start
    monkeypatch.setattr(time, "time", lambda: now)
    ct.refresh(db, s, w)
    now = start + ct.RECHECK - market.DAY
    ct.refresh(db, s, w)
    saved = ct.view(db, s, w)
    assert saved["checked"] == now
    now += ct.STALE_AFTER
    # Another cache write removes expired keys before the next scheduled read.
    catalogue.remember(db, "other", {})
    if fail_at == "marketplace/products":
        responses["blueprints/export"] = [BLUEPRINT | {"id": 555}]
    responses[fail_at] = 500
    with pytest.raises(RuntimeError):
        ct.refresh(db, s, w)
    stale = ct.view(DB(s.common.db_path), s, w)
    assert stale["stale"] and stale["checked"] == saved["checked"]
    assert stale["rows"] == saved["rows"] and stale["blueprint"] == 327
    now = saved["checked"] + ct.WEEK
    assert not ct.view(db, s, w).get("rows")


def offer(key, country, cents, **props):
    return OFFER | {
        "id": key,
        "user": OFFER["user"] | {"country_code": country, "username": f"store{key}"},
        "price": {"currency": "USD", "cents": cents},
        **props,
    }


def test_snapshot_uses_condition_even_for_graded_offers_and_old_cache(env):
    db, s, _, _, responses = env
    conditions = ["Near Mint", "Mint", "Lightly Played", "Not Mint", None]
    responses["marketplace/products"]["327"] = [
        offer(
            i,
            "GB",
            500,
            graded=True,
            description="PSA 10",
            properties_hash=OFFER["properties_hash"] | {"condition": condition},
        )
        for i, condition in enumerate(conditions, 1)
    ]
    ct.daily(db, s)
    feed = catalogue.recall(db, "ct:offers:327")
    feed["rows"].append(feed["rows"][0] | {"condition": "Poor", "seller": "old offer"})
    catalogue.remember(db, "ct:offers:327", feed)
    sweep.run(db, s, browser=lambda: FakeBrowser([]), notify_on=False)
    client = TestClient(create_app(s, db), base_url="https://sleeper.example")
    data = client.get("/api/v1/deals?want=1&show=all").json()
    assert [r["id"] for r in data["cardtrader"]["rows"]] == [1, 2]
    assert {r["item_id"] for r in data["deals"]} == {"ct327-1", "ct327-2"}
    for path in ("/?want=1", "/reports/1"):
        page = client.get(path).text
        assert "store1" in page and "store2" in page
        assert all(name not in page for name in ("store3", "store4", "store5", "old offer"))


def test_country_offers_stay_on_the_card_even_after_price_drops(env, monkeypatch):
    db, s, w, calls, responses = env
    db.save_want(w | {"raw_max": 10}, w["_id"])
    responses["marketplace/products"]["327"] = [
        offer(1, "GB", 600),
        offer(2, "US", 700),
        offer(3, "CA", 100),
        offer(4, "US", 1100),
        offer(5, "IT", 200, graded=True, description="PSA 10"),
    ]
    ct.daily(db, s)
    sent = []
    monkeypatch.setattr(sweep.notify, "send", lambda *a, **k: sent.append(a) or "sent")

    def run():
        return sweep.run(db, s, browser=lambda: FakeBrowser([]))

    run_id = run()
    assert len(sent) == 1 and "0 deals live" in sent[0][1]
    assert not db.all("SELECT * FROM alerts") and not db.all("SELECT * FROM run_alerts")
    sent.clear()
    assert db.one("SELECT deals FROM runs WHERE id=?", run_id)["deals"] == 0
    digest = summary.gather(db, s)
    assert digest["live"] == 0 and not digest["new_other"] and not digest["new_raw"]
    assert dict(db.all("SELECT name, count FROM run_sources WHERE run_id=?", run_id)) == {
        "eBay": 0,
        "CardTrader": 3,
    }
    assert not db.all("SELECT * FROM sold")
    client = TestClient(create_app(s, db), base_url="https://sleeper.example")
    page = client.get("/deal/ct327-1/raw").text
    assert "Open on CardTrader" in page and "www.cardtrader.com/en/cards/327" in page
    assert "landed at" not in page and "free delivery" not in page
    assert "store5" in client.get("/?want=1").text
    api = client.get("/api/v1/deals?want=1").json()
    assert len(api["cardtrader"]["rows"]) == 5 and len(api["deals"]) == 2
    for row in api["deals"]:
        assert row["shop"] == "CardTrader" and row["kind_label"] == "Raw"
        assert row["delivery"] is None and row["ebay_url"].endswith("/en/cards/327")
    run()
    assert not sent and len(calls) == 3
    db.run("DELETE FROM catalogue_cache WHERE key = 'ct:offers:327'")
    responses["marketplace/products"]["327"] = [offer(1, "GB", 540), offer(2, "US", 650)]
    ct.daily(db, s)
    run()
    assert not sent and not db.all("SELECT * FROM alerts")
    assert "$5.40" in client.get("/?want=1").text
    db.run("DELETE FROM catalogue_cache WHERE key = 'ct:offers:327'")
    responses["marketplace/products"]["327"] = []
    ct.daily(db, s)
    run()
    assert not db.all("SELECT * FROM listings WHERE active = 1")
    assert not outcomes.candidates(db, sweep.dt.datetime.now())


def test_seller_reported_psa_never_alerts_or_counts_towards_ebay_scarcity(env, monkeypatch):
    db, s, w, _, responses = env
    db.save_want(w | {"raw": False, "raw_max": 20}, 1)
    responses["marketplace/products"]["327"] = [
        OFFER,
        offer(2, "US", 2500, graded=True, description="PSA 10"),
        offer(3, "GB", 1500, graded=True, description="PSA 9"),
        offer(4, "GB", 1000, graded=True, description="BGS 10"),
    ]
    ct.daily(db, s)
    sent = []
    db.put("baseline_done", True)
    monkeypatch.setattr(sweep.notify, "send", lambda *a, **k: sent.append(a) or "sent")
    sweep.run(db, s, browser=lambda: FakeBrowser([]))
    assert not sent
    assert not fresh.turned_up(db)(w, "-")
    assert [r["item_id"] for r in db.all("SELECT * FROM listings")] == ["ct327-2"]
    db.save_want(w | {"raw": False, "grades": "any", "max": {"g9": 20}}, 1)
    sweep.run(db, s, browser=lambda: FakeBrowser([]))
    assert not sent
    assert db.one("SELECT star FROM listings WHERE item_id='ct327-3'")["star"] == "g9"
    client = TestClient(create_app(s, db), base_url="https://sleeper.example")
    deals = client.get("/api/v1/deals?want=1").json()["deals"]
    assert {d["kind_label"] for d in deals} == {"PSA 9", "PSA 10"}


def test_stale_unpriced_and_blocked_offers_never_alert(env, monkeypatch):
    db, s, w, _, responses = env
    db.save_want(w | {"raw_max": 10}, 1)
    responses["marketplace/products"]["327"] = [
        OFFER,
        offer(2, "GB", 10, price={"currency": "GBP", "cents": 400}),
        offer(3, "US", 10, price={"currency": "EUR", "cents": 400}),
    ]
    db.run("INSERT INTO blocked (item_id, reason) VALUES ('ct327-1', 'dismissed')")
    ct.daily(db, s)
    sent = []
    db.put("baseline_done", True)
    monkeypatch.setattr(sweep.notify, "send", lambda *a, **k: sent.append(a) or "sent")
    sweep.run(db, s, browser=lambda: FakeBrowser([]))
    assert not sent and not db.all("SELECT * FROM listings")
    db.put("reports.fx", {"rate": 0.8, "date": report_sources.today().isoformat()})
    sweep.run(db, s, browser=lambda: FakeBrowser([]))
    assert not sent
    client = TestClient(create_app(s, db), base_url="https://sleeper.example")
    (deal,) = client.get("/api/v1/deals?want=1").json()["deals"]
    assert deal["quote_currency"] == "GBP" and deal["total"] == 5
    feed = catalogue.recall(db, "ct:offers:327")
    feed["checked"] -= ct.STALE_AFTER
    catalogue.remember(db, "ct:offers:327", feed)
    db.run("DELETE FROM alerts")
    sweep.run(db, s, browser=lambda: FakeBrowser([]))
    assert not sent and not db.all("SELECT * FROM listings WHERE active = 1")
    client = TestClient(create_app(s, db), base_url="https://sleeper.example")
    page = client.get("/?want=1").text
    assert "Older snapshot" in page and "Refresh in market report" in page
    assert "3 offers from" not in page and "GBP 4.00" in page and "EUR 4.00" in page


def test_union_arena_collector_number_language_and_star_ceiling(env):
    db, s, _, _, responses = env
    w = {
        "set": "FMA",
        "who": "Edward Elric",
        "cards": "UE09BT/FMA-1-012_p1 SR★★★",
        "_id": 1,
        "rawmax": {"3": 10},
    }
    responses["expansions"] = [{"id": 8, "code": "ue09bt", "game_id": 21}]
    responses["blueprints/export"] = [
        BLUEPRINT
        | {
            "name": "Edward Elric",
            "version": "Gold Signed",
            "fixed_properties": {"collector_number": "UE09BT-012 ★ ★ ★"},
        }
    ]
    responses["marketplace/products"]["327"] = [
        OFFER | {"properties_hash": {"union_arena_language": "en", "condition": "Near Mint"}}
    ]
    ct.refresh(db, s, w)
    (row,) = ct.collect(ct.view(db, s, w), w, db.defaults(), None)
    assert row["star"] == "3" and row["cap"] == 10 and row["deal"]


def test_unknown_condition_and_seller_metadata_do_not_hide_other_offers():
    odd = OFFER | {
        "user": {},
        "bundle_size": None,
        "graded": True,
        "properties_hash": {"mtg_language": "en"},
    }
    rows = ct.offers({"327": [odd, OFFER]}, 327)
    assert len(rows) == 2 and rows[0]["condition"] == "Unspecified"
    assert rows[0]["country"] == "Unknown" and rows[0]["zero"] is None


@pytest.mark.parametrize("age", [22.5, 23.5])
def test_evening_sweep_keeps_offers_until_after_daily_refresh(env, monkeypatch, age):
    db, s, w, calls, _ = env
    now = int(time.time())
    monkeypatch.setattr(time, "time", lambda: now)
    ct.refresh(db, s, w)
    now += int(age * 3600)
    assert ct.collect(ct.view(db, s, w), w, db.defaults(), None)
    ct.daily(db, s)
    assert len(calls) == 4 and ct.view(db, s, w)["checked"] == now


@pytest.mark.parametrize("failure", [KeyError, RuntimeError])
def test_failed_printings_do_not_starve_the_remaining_wants(env, monkeypatch, failure):
    db, s, _, _, _ = env
    for key in range(2, 5):
        db.save_want(CARD | {"cardtrader": key})
    seen = []

    def check(_db, _s, w, **_kwargs):
        seen.append(w["_id"])
        if w["_id"] < 4:
            raise failure()

    monkeypatch.setattr(ct, "refresh", check)
    with pytest.raises(RuntimeError):
        ct.daily(db, s)
    if failure is RuntimeError:
        assert seen == [1, 2, 3]
        with pytest.raises(RuntimeError):
            ct.daily(db, s)
    assert seen[:4] == [1, 2, 3, 4]


def test_ambiguous_seller_grade_is_reference_only():
    assert ct.grade("CGC 9, equivalent to PSA 10") == "Graded"
    assert ct.grade("Potential PSA 10") == "Graded"


def test_cache_error_preserves_previous_offers_and_does_not_lose_ebay_results(env, monkeypatch):
    db, s, w, _, _ = env
    w = {"who": "Vegito", "set": "DBS", "q": "vegito psa 10", "cardtrader": 327}
    db.save_want(w, 1)
    ct.daily(db, s)
    sweep.run(db, s, browser=lambda: FakeBrowser([]), notify_on=False)
    saved = db.one("SELECT last_run FROM listings WHERE item_id = 'ct327-1'")["last_run"]

    def broken(*_args):
        raise ValueError("malformed snapshot")

    monkeypatch.setattr(ct, "collect", broken)
    ebay = {
        "id": "111",
        "title": "PSA 10 Vegito BT7-118 SPR Dragon Ball Super",
        "price": "$700",
        "text": "$700",
    }
    run = sweep.run(db, s, browser=lambda: FakeBrowser([ebay]), notify_on=False)
    assert db.one("SELECT status FROM runs WHERE id = ?", run)["status"] == "success"
    assert dict(db.all("SELECT item_id, last_run FROM listings WHERE active")) == {
        "111": run,
        "ct327-1": saved,
        "ct327-2": saved,
    }


def test_missing_manual_blueprint_is_a_cached_miss_not_a_service_outage(env):
    db, s, w, calls, responses = env
    db.save_want(w | {"cardtrader": 900}, 1)
    responses["marketplace/products"] = 404
    ct.daily(db, s)
    ct.daily(db, s)
    assert len(calls) == 1 and ct.view(db, s, db.want(1))["unmatched"]


def test_empty_expansion_and_missing_magic_finish(env):
    db, s, w, _, responses = env
    responses["blueprints/export"] = []
    ct.daily(db, s)
    assert ct.view(db, s, w)["unmatched"]
    props = {"mtg_language": "en", "condition": "Near Mint"}
    responses["marketplace/products"]["327"] = [OFFER | {"properties_hash": props}]
    manual = w | {"cardtrader": 327}
    ct.refresh(db, s, manual)
    snapshot = ct.view(db, s, manual)
    assert snapshot["unverified"] == 1 and snapshot["rows"] == []


@pytest.mark.parametrize("status,recovers", [(429, True), (503, True), (503, False), (401, False)])
def test_daily_retries_one_short_pause_then_checks_later_wants(env, monkeypatch, status, recovers):
    db, s, w, calls, _ = env
    db.save_want(CARD | {"cardtrader": 327})
    request = net.request
    now = time.time()
    waits = []

    def sleep(seconds):
        nonlocal now
        now += seconds
        if seconds > 1:
            waits.append(seconds)

    def transient(*args, **kwargs):
        if not waits or not recovers:
            return net.Response(status, {"retry-after": "60"}, b"", 0, 1, 0)
        return request(*args, **kwargs)

    monkeypatch.setattr(time, "time", lambda: now)
    monkeypatch.setattr(time, "sleep", sleep)
    monkeypatch.setattr(net, "request", transient)
    if not recovers:
        with pytest.raises(RuntimeError):
            ct.daily(db, s)
        assert waits == ([] if status == 401 else [60])
        assert db.get("cardtrader.after", 0) == 1
        return
    ct.daily(db, s)
    assert waits == [60] and len(calls) == 3
    assert ct.view(db, s, w)["rows"] == ct.view(db, s, db.want(2))["rows"]


def test_first_sweep_waits_for_ebay_before_setting_the_baseline(env, monkeypatch):
    db, s, w, _, _ = env
    db.save_want(w | {"raw_max": 10}, 1)
    ct.daily(db, s)
    sent = []
    monkeypatch.setattr(sweep.notify, "send", lambda *a, **k: sent.append(a[1]) or "sent")
    sweep.run(db, s, browser=lambda: FakeBrowser(None))
    assert sent == ["Problem: the sweep failed"]
    assert not db.get("baseline_done", False)
    sweep.run(db, s, browser=lambda: FakeBrowser([]))
    assert db.get("baseline_done", False)
    assert len(sent) == 2 and "0 deals live" in sent[-1]
    assert not db.all("SELECT * FROM run_alerts")


def test_cardtrader_stays_quiet_when_ebay_does_not_answer(env, monkeypatch):
    db, s, w, _, _ = env
    db.save_want(w | {"raw_max": 10}, 1)
    ct.daily(db, s)
    db.put("baseline_done", True)
    sent = []
    monkeypatch.setattr(sweep.notify, "send", lambda *a, **k: sent.append(a) or "sent")
    run = sweep.run(db, s, want_ids=[1], browser=lambda: FakeBrowser(None))
    assert db.one("SELECT status FROM runs WHERE id=?", run)["status"] == "failed"
    assert not sent
    assert (
        db.one("SELECT count FROM run_sources WHERE run_id=? AND name='CardTrader'", run)["count"]
        == 1
    )


def test_cardtrader_tiles_use_the_selected_art_but_never_as_a_seller_photo(env):
    db, s, w, _, _ = env
    db.save_want(w | {"raw_max": 10, "refs": ["other.jpg", "chosen.jpg"], "skip": ["other.jpg"]}, 1)
    client = TestClient(create_app(s, db), base_url="https://sleeper.example")
    ct.daily(db, s)
    sweep.run(db, s, browser=lambda: FakeBrowser([]), notify_on=False)
    path = "/api/v1/deals?want=1&show=new"
    assert client.get(path).json()["deals"][0]["image"] == ""
    for name in ("other.jpg", "chosen.jpg"):
        Image.new("RGB", (500, 700), "blue").save(s.refs_dir / name)
    thumb = "/small/chosen.jpg"
    for show in ("new", "deals", "all"):
        feed = client.get(f"/api/v1/deals?show={show}").json()
        assert feed["total"] == 0 and not feed["deals"] and feed["cardtrader"] is None
        assert feed["counts"]["kind"]["raw"] == 0
        (row,) = client.get(f"/api/v1/deals?want=1&show={show}").json()["deals"]
        assert row["image"] == thumb and row["image_full"] == "/refs/chosen.jpg"
    assert client.get(thumb).headers["content-type"] == "image/jpeg"
    assert not client.get("/api/search").json()["deals"]
    assert "sleeper_live_deals 0" in client.get("/metrics").text
    for view in ("table", "cards"):
        for show in ("new", "deals", "all"):
            assert "ct327-1" not in client.get(f"/?show={show}&view={view}").text
        page = client.get(f"/?want=1&show=all&view={view}").text
        assert f'src="{thumb}"' in page and 'src="/refs/chosen.jpg"' in page
    detail = client.get("/api/v1/deals/ct327-1/raw").json()
    assert detail["image"] == thumb and detail["photo"] == "" and not detail["gallery"]
    assert detail["seller_info"] == {
        "region": "UK",
        "store": "seller <1>",
        "condition": "Near Mint",
        "finish": "Foil",
    }
    assert not any("before delivery" in reason for reason in detail["reasons"])
    assert any("ceiling" in reason for reason in detail["reasons"])
    assert "/refs/chosen.jpg" in detail["refs"]
    assert db.one("SELECT img FROM listings WHERE item_id='ct327-1'")["img"] == ""


def test_cardtrader_skips_uncertain_art_and_keeps_marketplace_photos(env):
    from sleeper import pictures

    _, s, w, _, _ = env
    for name in ("one.jpg", "two.jpg"):
        Image.new("RGB", (50, 70), "green").save(s.refs_dir / name)
    for skip in ([], ["one.jpg", "two.jpg"]):
        spec = w | {"refs": ["one.jpg", "two.jpg"], "skip": skip}
        row = {"want": spec, "want_id": 1, "item_id": "ct327-1", "img": ""}
        assert pictures.url(pictures.with_card_art([row], s.refs_dir)[0]) == ""
    row = {"want": w | {"refs": ["one.jpg"]}, "want_id": 1, "item_id": "ct327-1", "img": ""}
    seller = "https://example.com/seller.jpg"
    rows = pictures.with_card_art(
        [row, row | {"item_id": "123"}, row | {"img": seller}], s.refs_dir
    )
    assert [pictures.url(r) for r in rows] == ["/small/one.jpg", "", seller]


def test_store_and_region_survive_title_separators_and_refresh(env):
    db, s, w, _, responses = env
    db.save_want(w | {"raw_max": 10}, 1)
    client = TestClient(create_app(s, db), base_url="https://sleeper.example")
    for region, store in (("US", "North · West"), ("UK", "Another store")):
        responses["marketplace/products"]["327"] = [
            OFFER | {"user": OFFER["user"] | {"username": store, "country_code": region}}
        ]
        db.run("DELETE FROM catalogue_cache WHERE key = 'ct:offers:327'")
        ct.daily(db, s)
        sweep.run(db, s, browser=lambda: FakeBrowser([]), notify_on=False)
        (row,) = client.get("/api/v1/deals?want=1").json()["deals"]
        assert row["seller_info"]["region"] == region and row["seller_info"]["store"] == store
    db.run("UPDATE listings SET seller_info=NULL")
    assert client.get("/api/v1/deals/ct327-1/raw").json()["seller_info"] is None
