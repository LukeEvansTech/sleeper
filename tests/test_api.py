"""The New view and the JSON a phone app reads, against a swept database."""

import pytest
from fastapi.testclient import TestClient
from fieldkit import notify
from pagetext import plain
from sleeper import config, sweep
from sleeper.db import DB
from sleeper.web import create_app

ROW = {
    "id": "111",
    "title": "PSA 10 Vegito BT7-118 SPR Dragon Ball Super",
    "price": "$700.00",
    "text": "PSA 10 Vegito BT7-118 SPR $700.00 +$5.64 delivery 3 bids 35m left",
    "img": "https://i.ebayimg.com/images/g/x/s-l140.jpg",
}
BIN = {**ROW, "text": "PSA 10 Vegito BT7-118 SPR $700.00 +$5.64 delivery"}  # buy it now


class FakeBrowser:
    def __init__(self, rows):
        self.rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def search(self, url):
        return [] if "LH_Sold" in url else self.rows

    def item_photos(self, _item_id):
        return []


@pytest.fixture(name="env")
def fixture_env(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    monkeypatch.setenv("SLEEPER_PUBLIC_URL", "https://sleeper.example")
    s = config.load()
    db = DB(s.common.db_path)
    return s, db, TestClient(create_app(s, db), base_url="https://sleeper.example")


def test_new_view_and_json_api(env, monkeypatch):
    """The New view lists deals first seen in the last day, and /api/v1 gives a phone app the same
    listings, deal page and wants as the pages."""
    s, db, client = env
    monkeypatch.setattr(sweep.notify, "send", lambda *a, **k: "sent")
    client.post(
        "/api/import",
        json={
            "wants": [
                {
                    "set": "DBS",
                    "who": "Vegito",
                    "q": "vegito psa 10",
                    "max": {"any": 1150},
                }
            ],
            "pop": {"fetched": "2026-11-04", "rows": []},
        },
    )
    old = {**BIN, "id": "333", "price": "$640.00"}
    sweep.run(db, s, browser=lambda: FakeBrowser([BIN, old, ROW]))
    db.run("UPDATE listings SET first_seen = '2020-01-01T00:00:00' WHERE item_id = '333'")

    every = client.get("/api/v1/deals").json()
    assert every["show"] == "deals" and every["sort"] == "deal" and every["new_hours"] == 24
    assert every["sections"] == [] and {d["section"] for d in every["deals"]} <= {"Slabs", "Raw"}
    one = client.get(f"/api/v1/deals?want={db.wants()[0]['_id']}&show=all").json()
    assert one["sort"] == "price" and one["sections"] == ["Raw", "Slabs"]  # cheapest first
    assert one["finish"] == "" and every["finish"] == ""
    # a copy I hold is marked on its deals, in both views and for the phone
    pill = '<span class="badge ok">Have raw</span>'
    assert {d["mark"] for d in every["deals"]} == {""} and pill not in client.get("/").text
    db.run("INSERT INTO owned (want_id, grade) VALUES (?, 'Raw')", db.wants()[0]["_id"])
    assert {d["mark"] for d in client.get("/api/v1/deals").json()["deals"]} == {"Have raw"}
    deal = client.get("/api/v1/deals/333/psa").json()
    assert deal["mark"] == "Have raw"
    assert pill in client.get("/").text and pill in client.get("/?view=cards").text
    db.run("DELETE FROM owned")
    assert "Slabs" in client.get(f"/?want={db.wants()[0]['_id']}&show=all").text
    ids = {d["item_id"]: d for d in every["deals"]}
    assert ids["111"]["new"] is True and ids["333"]["new"] is False
    assert ids["333"]["total"] == pytest.approx(645.64) and ids["333"]["ceiling"] == 1150
    assert ids["333"]["ebay_url"] == "https://www.ebay.com/itm/333"
    assert ids["333"]["gixen_url"] is None  # buy it now: nothing to snipe
    assert ids["333"]["first_seen"].startswith("2020-01-01T00:00:00")
    assert len(ids["333"]["first_seen"]) > 19  # carries its UTC offset
    assert every["last_sweep"]["started"].endswith("+00:00")

    new = client.get("/api/v1/deals?show=new").json()
    assert new["sort"] == "new" and [d["item_id"] for d in new["deals"]] == ["111"]
    page = client.get("/?show=new&sort=new")
    assert "Vegito (1)</option>" in page.text  # the card picker counts new deals only
    assert "1 new deal" in plain(page.text) and "/deal/333/psa" not in page.text
    assert '<option value="new" selected>New</option>' in page.text
    assert "/design/app.css?v=" in page.text and 'data-app="sleeper"' in page.text
    assert client.get("/api/v1/deals?show=nonsense").json()["show"] == "all"

    one = client.get("/api/v1/deals/333/psa").json()
    assert one["reasons"] and one["links"][0]["url"].startswith("https://www.ebay.com/")
    assert [o["item_id"] for o in one["others"]] and one["photo"].startswith("https://")
    assert client.get("/api/v1/deals/999/psa").status_code == 404

    wants = client.get("/api/v1/wants").json()
    assert wants["total"] == 1 and wants["sets"][0]["name"] == "DBS"
    assert wants["defaults"] == db.defaults()
    assert wants["sets"][0]["wants"][0]["name"] == "Vegito"
    assert wants["sets"][0]["wants"][0]["deals"] >= 1
    assert wants["sets"][0]["wants"][0]["ceilings"] == {"graded": {"any": 1150}, "raw": {}}
    assert client.get("/api/v1/ended").json() == {
        "total": 0,
        "sold": 0,
        "tally": {"open": 0, "range": 0, "lost": 0},
        "deals": [],
        "franchises": [],
        "view_labels": {"list": "Table", "cards": "Cards"},
    }

    assert client.post("/api/v1/deals/999/psa/block", json={}).status_code == 404
    assert client.post("/api/v1/deals/333/psa/block", json={"reason": "damaged"}).json() == {
        "blocked": "333"
    }
    assert "333" not in {d["item_id"] for d in client.get("/api/v1/deals").json()["deals"]}
    assert db.one("SELECT reason FROM blocked WHERE item_id = '333'")["reason"] == "damaged"


def test_auction_rating_and_forecast_on_the_phone_and_web(env, monkeypatch):
    s, db, client = env
    monkeypatch.setattr(sweep.notify, "send", lambda *a, **k: "sent")
    client.post(
        "/api/import",
        json={"wants": [{"set": "DBS", "who": "Vegito", "q": "v", "max": {"any": 40}}]},
    )
    for item, price in enumerate((26, 45, 60)):
        db.run(
            "INSERT INTO sold (item_id, want_id, kind, star, usd, date, title) "
            "VALUES (?, ?, 'psa', '-', ?, date('now'), 'Vegito PSA 10')",
            str(item),
            db.wants()[0]["_id"],
            price,
        )
    row = {**ROW, "price": "$4.25", "text": "Vegito PSA 10 $4.25 +$5.75 delivery 3 bids 35m left"}
    sweep.run(db, s, browser=lambda: FakeBrowser([row]))

    tile = client.get("/api/v1/deals").json()["deals"][0]
    detail = client.get("/api/v1/deals/111/psa").json()
    assert tile["rating"] == detail["rating"] == "great"
    assert tile["deal"] and detail["deal"]
    assert detail["total"] == 10 and detail["expected"] == 45 and detail["max_bid"] == 34.24
    assert not detail["steal"]
    assert "$10.00 delivered (78% below market)" in detail["advice"]
    assert "Expected finish $45 before delivery" in detail["advice"]
    assert "bid up to $34.24" in detail["advice"]
    page = plain(client.get("/deal/111/psa").text)
    assert detail["advice"] in page and "Expected finish $45 before delivery." in page


def test_a_sent_alert_is_in_the_notification_history(env, monkeypatch):
    """Once the app is built, an alert sent with no db of its own is kept where the phone reads."""
    _s, _db, client = env
    assert client.get("/api/v1/notifications").json()["total"] == 0
    monkeypatch.setattr(notify, "_apprise", lambda *a, **k: "sent")
    assert notify.send("stub://", "A deal", "Vegito at $700") == "sent"

    got = client.get("/api/v1/notifications")
    assert got.status_code == 200 and got.json()["total"] == 1
    assert got.json()["items"][0]["title"] == "A deal"


def test_one_cards_listings_sit_under_raw_then_slabs():
    from sleeper import groups

    rows = [{"kind": "raw", "n": 1}, {"kind": "psa", "n": 2}, {"kind": "raw", "n": 3}]
    got = groups.grouped(rows, "kind", lambda r: r["n"])
    assert [(t, [r["n"] for r in g]) for t, g in got] == [("Raw", [1, 3]), ("Slabs", [2])]


@pytest.mark.parametrize(
    "who,foil,want",
    [
        ("Cloud FIN #551 Surge", None, "Surge foil"),
        ("Tifa PF25 #9 Promo, Foil", None, "Foil"),
        ("Aerith FIN #300", True, "Foil"),
        ("Sephiroth FIN #9 Neon Ink", None, "Neon Ink foil"),
        ("Yuna Halo Foil", None, "Halo foil"),
        ("Vivi FIN #44 Non-foil", True, ""),
        ("Vegito", None, ""),
        ("Wretched Banquet FIN #120", None, ""),
        ("Lt. Surge's Raichu 58/217", None, ""),
        ("Vivi FIN #44 Not Foil", True, ""),
        ("Vivi FIN #44 Non - Foil", None, ""),
        ("Example HOC #84 Non-Surge Foil", None, "Foil"),
        ("Example HOC #84 Non-Surge", None, ""),
    ],
)
def test_a_cards_finish_comes_from_its_title_or_foil_key(who, foil, want):
    from sleeper import groups

    assert groups.finish({"who": who} | ({"foil": foil} if foil else {})) == want


@pytest.mark.parametrize(
    "who,finish,rarity,number",
    [
        ("Cloud, Midgar Mercenary FIN #0520", "Surge foil", "Mythic rare", "FIN #520"),
        ("Traveling Chocobo FIN #551a", "Neon Ink foil", "Mythic rare", "FIN #551a"),
        ("Cloud FIN #564 Foil", "Chocobo Track foil", "Mythic rare", "FIN #564"),
        ("Terra FIC #212 Borderless, Surge Foil", "Surge foil", "Mythic rare", "FIC #212"),
        ("Aerith FIN #519", "Surge foil", "Rare", "FIN #519"),
    ],
)
def test_printing_rows_without_listings(env, who, finish, rarity, number):
    _, db, client = env
    wid = db.save_want({"set": "FIN", "who": who, "q": "example"})
    query = f"?want={wid}&show=all"
    page = client.get("/api/v1/deals" + query).json()
    assert page["finish"] == finish
    assert page["printing_rows"] == [
        [finish, "Borderless", rarity],
        ["Final Fantasy", number, "English"],
    ]
    web = client.get("/" + query).text
    for labels in page["printing_rows"]:
        assert "".join(f'<span class="badge">{label}</span>' for label in labels) in web


def test_badges_write_a_promos_letter_number_as_printed(env):
    _, db, client = env
    wid = db.save_want({"set": "FIN", "who": "Example RFIN #J2", "q": "example"})
    page = client.get(f"/api/v1/deals?want={wid}").json()
    assert page["printing_rows"] == [["Final Fantasy", "RFIN #J2"]]


def test_badges_do_not_borrow_another_cards_printing(env):
    _, db, client = env
    wid = db.save_want({"set": "FIN", "who": "Example FIN #520 Non-foil", "q": "example"})
    page = client.get(f"/api/v1/deals?want={wid}").json()
    assert page["finish"] == ""
    assert page["printing_rows"] == [["Final Fantasy", "FIN #520"]]
    assert client.get("/api/v1/deals").json()["printing_rows"] == []


def test_a_non_surge_want_overrides_a_surge_badge(env):
    _, db, client = env
    wid = db.save_want({"set": "FIN", "who": "Cloud FIN #520 Non-Surge Foil", "q": "example"})
    page = client.get(f"/api/v1/deals?want={wid}").json()
    assert page["finish"] == "Foil" and "Surge foil" not in page["printing_rows"][0]


@pytest.mark.parametrize("treatment,expected", [("Non-foil", ""), ("Etched foil", "Etched foil")])
def test_explicit_finish_wins_over_a_matching_checklist_entry(env, treatment, expected):
    _, db, client = env
    wid = db.save_want({"set": "FIN", "who": f"Cloud FIN #520 {treatment}", "q": "example"})
    page = client.get(f"/api/v1/deals?want={wid}").json()
    assert "Mythic rare" in page["printing_rows"][0]
    assert page["finish"] == expected
