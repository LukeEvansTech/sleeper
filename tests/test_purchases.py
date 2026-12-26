"""Purchases in the web editor and the Owned list."""

import re
import sqlite3

import pytest
from fastapi.testclient import TestClient
from pagetext import confirmation
from sleeper import config
from sleeper.db import DB
from sleeper.web import create_app

INLINE = {"Accept": "application/json"}
DETAILS = {"bought_on": "2024-02-29", "paid": "1200.07", "currency": "GBP"}
LIST = "/owned?view=purchases"


@pytest.fixture(name="env")
def fixture_env(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    s = config.load()
    db = DB(s.common.db_path)
    for who in ("First", "Second"):
        db.save_want({"set": "FIN", "who": who, "q": who})
    db.mark_owned(1, "PSA 9")
    db.set_market(1, 250, "2025-07-01")
    return db, TestClient(create_app(s, db), base_url="http://localhost")


def version(html, action, name="version"):
    form = html.split(f'action="{action}"', 1)[1].split("</form>", 1)[0]
    return re.search(rf'name="{name}" value="([^"]+)"', form)[1]


def draft(client, path="/wants/1/purchase"):
    return DETAILS | {"version": version(client.get(LIST).text, path), "view": "purchases"}


def test_old_database_keeps_the_actual_ownership_date_and_market_price(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as c:
        c.executescript(
            "CREATE TABLE owned (want_id INTEGER PRIMARY KEY, grade TEXT NOT NULL,"
            " owned_on TEXT NOT NULL, market_usd REAL, market_on TEXT);"
            "INSERT INTO owned VALUES (1,'Raw','2023-05-10',50.50,'2023-05-15');"
        )
    db = DB(path)
    db.save_want({"who": "First", "set": "FIN"}, enabled=False)
    row = DB(path).owned()[1]
    assert row["owned_on"] == "2023-05-10" and row["market_usd"] == 50.50
    assert row["paid_minor"] is row["paid_currency"] is None


def test_record_and_correct_a_purchase_while_adding_another_copy(env):
    db, client = env
    url = "/wants/2"
    path = url + "/owned"
    form = DETAILS | {"version": version(client.get(url).text, path), "grade": "Raw"}
    response = client.post(path, data=form)
    assert "£1,200.07" in response.text and DETAILS["bought_on"] in response.text
    assert not db.want(2)["_enabled"] and db.owned()[2]["grade"] == "Raw"
    assert client.post(path, data=form | {"paid": "4"}).status_code == 409
    with db.tx() as c:
        db.own(c, 2, "Raw x2")
    assert db.owned()[2]["paid_minor"] == 120007
    page = client.get(url).text
    assert 'value="1200.07"' in page and 'value="GBP" selected' in page
    path = url + "/purchase"
    form = DETAILS | {"version": version(page, path), "currency": "USD", "paid": "0.29"}
    saved = client.post(path, data=form | {"grade": "PSA 10"})
    assert "Purchase saved" in saved.text and "$0.29" in saved.text
    assert db.owned()[2]["grade"] == "Raw x2"
    assert db.owned()[2]["paid_minor"] == 29 and not db.want(2)["_enabled"]


def test_backfill_from_the_list_keeps_worth_separate_and_returns_the_next_version(env):
    db, client = env
    path = "/wants/1/purchase"
    form = draft(client)
    r = client.post(path, data=form, headers=INLINE)
    assert r.status_code == 200 and r.json()["paid"] == "£1,200.07"
    row = db.owned()[1]
    assert row["grade"] == "PSA 9" and row["owned_on"] == "2024-02-29"
    assert row["market_usd"] == 250 and row["market_on"] == "2025-07-01"
    assert (
        "$250" in client.get("/owned").text and "£1,200.07" in client.get("/owned?view=cards").text
    )
    assert client.get("/api/v1/owned").json()["worth"] == 250
    assert not db.want(1)["_enabled"]
    conflict = client.post(path, data=form | {"paid": "900"}, headers=INLINE)
    assert conflict.status_code == 409 and conflict.json()["error"]
    assert db.owned()[1] == row
    form.update(version=r.json()["version"], paid="0", currency="EUR")
    free = client.post(path, data=form, headers=INLINE)
    assert free.json()["paid"] == "€0.00" and db.owned()[1]["paid_minor"] == 0
    assert 'data-missing="0"' in client.get(LIST).text
    form.update(version=free.json()["version"], paid="")
    plain = client.post(path, data=form, follow_redirects=False)
    assert plain.status_code == 303 and plain.headers["location"] == LIST + "#own-1"
    assert db.owned()[1]["paid_minor"] is db.owned()[1]["paid_currency"] is None
    assert 'data-missing="1"' in client.get(LIST).text


@pytest.mark.parametrize(
    "key,bad",
    [
        ("paid", "-1"),
        ("paid", "1.234"),
        ("paid", "1e9"),
        ("paid", "NaN"),
        ("paid", "1" * 100),
        ("bought_on", "2025-02-29"),
        ("bought_on", "2099-01-01"),
        ("bought_on", ""),
        ("currency", "XXX"),
    ],
)
def test_invalid_purchase_keeps_the_form_and_never_claims_a_want(env, key, bad):
    db, client = env
    path = "/wants/2/owned"
    data = DETAILS | {
        "version": version(client.get("/wants/2").text, path),
        key: bad,
        "grade": "Raw",
    }
    result = client.post(path, data=data)
    assert result.status_code == 422 and 'aria-invalid="true"' in result.text
    assert 'value="Raw"' in result.text and 'value="' + bad + '"' in result.text
    assert db.want(2)["_enabled"] and 2 not in db.owned()
    before = db.owned()[1]
    result = client.post("/wants/1/purchase", data=draft(client) | {key: bad}, headers=INLINE)
    assert result.status_code == 422 and result.json()["field"] == key
    assert db.owned()[1] == before


def test_changing_a_purchase_invalidates_delete_and_want_again_confirmations(env):
    db, client = env
    path = "/wants/1/purchase"
    undo = "/wants/1/want-again"
    remove = "/wants/1/delete"
    old = confirmation(client, remove)
    client.post(path, data=draft(client))
    assert client.post(remove, data=old).status_code == 409
    assert "£1,200.07" in client.get(remove).text
    ask = client.post(undo)
    assert "Remove this purchase?" in ask.text and "£1,200.07" in ask.text
    assert not db.want(1)["_enabled"]
    confirmed = {"confirm_remove": version(ask.text, undo, "confirm_remove")}
    client.post(path, data=draft(client) | {"paid": "2.50"})
    assert client.post(undo, data=confirmed).status_code == 409
    assert db.owned()[1]["paid_minor"] == 250
    stale = draft(client)
    confirmed = {"confirm_remove": version(client.post(undo).text, undo, "confirm_remove")}
    assert client.post(undo, data=confirmed, follow_redirects=False).status_code == 303
    assert client.post(path, data=stale).status_code == 409
    assert db.want(1)["_enabled"] and not db.owned()


def test_incomplete_or_cross_site_edits_cannot_clear_a_price_or_change_cards(env):
    db, client = env
    path = "/wants/1/purchase"
    client.post(path, data=draft(client))
    saved = db.owned()
    form = draft(client)
    assert client.post(path, data=form, headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert client.post("/wants/2/purchase", data=form).status_code == 409
    assert client.post("/wants/999/purchase", data=form).status_code == 404
    for key in ("paid", "currency", "version", "bought_on"):
        assert (
            client.post(path, data={k: v for k, v in form.items() if k != key}).status_code == 409
        )
    assert db.owned() == saved


def test_matching_copies_cannot_replay_one_anothers_form(env):
    db, client = env
    db.save_want(db.want(1), 2)
    db.mark_owned(2, "PSA 9")
    db.set_market(2, 250, "2025-07-01")
    assert db.owned()[1] == db.owned()[2]
    assert client.post("/wants/2/purchase", data=draft(client)).status_code == 409
    assert db.owned()[2]["paid_minor"] is None
