"""The catalogue on the phone: the page's search, checks and one-use tokens, as JSON."""

import pytest
from fieldkit import net
from test_catalogue import (  # noqa: F401  pylint: disable=unused-import
    fixture_env,
    fixture_extra,
)

API = "/api/v1/catalogue"


def find(client, **terms):
    got = client.get(API, params={"name": "Fish"} | terms)
    assert got.status_code == 200
    return got.json()


def open_first(client):
    return client.get(f"{API}/{find(client)['token']}/0").json()


def test_a_blank_search_gives_the_choices_and_asks_no_one(env):
    _, client, calls = env
    got = client.get(API).json()
    assert got["rows"] == [] and got["token"] == "" and not calls
    assert {"value": "mtg", "label": "Magic"} in got["games"]
    assert {"value": "en", "label": "English"} in got["langs"]


@pytest.mark.parametrize(
    "action,grade,said",
    [
        ("want", "", "Added to Wanted."),
        ("own", "PSA 9", "Added to Owned."),
        ("submit", "", "Added to Grading, to submit."),
    ],
)
def test_a_printing_is_found_and_added_once(env, action, grade, said):
    db, client, _ = env
    row = find(client)["rows"][0]
    assert row["name"] == "Fish" and row["detail"].startswith("Set One · sv02 #203")
    assert row["image"].startswith("https://assets.tcgdex.net/")
    card = open_first(client)
    assert card["have"] == [] and "PSA 9" in card["grades"]
    assert {"label": "Set", "value": "Set One"} in card["facts"]

    body = {"token": card["token"], "action": action, "grade": grade}
    got = client.post(API + "/add", json=body)
    assert got.status_code == 201 and got.json() == {"message": said}
    assert client.post(API + "/add", json=body).status_code == 409  # a second press
    (want,) = db.wants()
    assert want["_enabled"] == (action == "want") and bool(db.owned()) == (action == "own")
    assert len(db.all("SELECT * FROM grading_cards")) == (action == "submit")

    card = open_first(client)
    state = {"want": "Watching", "own": "PSA 9", "submit": "Paused"}[action]
    assert card["token"] is None and [w["state"] for w in card["have"]] == [state]


def test_refusals_are_words_the_phone_can_show(env):
    db, client, _ = env
    token = open_first(client)["token"]
    for got, status in (
        (client.get(API, params={"name": "Fish", "start": -1}), 400),
        (client.get(API, params={"name": "x" * 101}), 502),
        (client.get(API + "/none/0"), 409),
        (client.post(API + "/add", json={"token": token, "action": "sell"}), 400),
        (client.post(API + "/add", json={"token": token, "action": "own"}), 400),
        (client.post(API + "/add", json={}), 409),
    ):
        assert got.status_code == status and got.json()["error"], got.url
    assert not db.wants()


def test_a_card_service_at_its_limit_says_when_to_try_again(extra, monkeypatch):
    db, client, _, _ = extra
    monkeypatch.setattr("sleeper.catalogue.pokemon", lambda *_: [])
    got = client.get(API, params={"name": "blocked"})
    assert got.status_code == 429 and int(got.headers["Retry-After"]) > 0
    assert "Try again at" in got.json()["error"] and not db.wants()


def test_a_wallet_printing_shows_its_art_from_this_server(extra, monkeypatch):
    _, client, _, _ = extra
    monkeypatch.setattr("sleeper.catalogue.pokemon", lambda *_: [])
    got = find(client)
    card = client.get(f"{API}/{got['token']}/0").json()
    assert card["image"] == f"/catalogue/art/{got['token']}/0"
    assert client.get(card["image"]).headers["content-type"] == "image/jpeg"
    assert {"label": "TCGplayer raw market, Holofoil", "value": "$2.15"} in card["facts"]


def test_a_printing_with_no_one_finish_says_so(env, monkeypatch):
    _, client, _ = env
    known = net.request

    def request(method, url, **kwargs):
        if url.endswith("/sv02-203"):
            return net.Response(200, {}, b'{"id":"sv02-203","rarity":"Rare"}', 34, 1, 0)
        return known(method, url, **kwargs)

    monkeypatch.setattr(net, "request", request)
    facts = open_first(client)["facts"]
    assert {"label": "Finish", "value": "Unverified"} in facts
    assert {"label": "Rarity", "value": "Rare"} in facts
