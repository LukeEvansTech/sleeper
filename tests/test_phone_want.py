"""Adding a want from the phone: the form the page draws, worded by the server, and the page's own
save path behind it. Every card name here is made up."""

# pylint: disable=redefined-outer-name  # pytest fixtures are injected by name

import json
import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from markupsafe import escape
from sleeper import config
from sleeper.db import DB
from sleeper.web import create_app

FIXTURES = Path(__file__).parent / "fixtures" / "phone"
# art files, the Advanced JSON and a pause for some days stay on the website
LEFT_OUT = {"refs", "extra", "pause_days"}
GOOD = {"who": "Quillfern Lantern Moth", "set": "ZZX", "q": "quillfern lantern moth psa 10"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    for name in list(os.environ):
        if name.startswith("SLEEPER_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    monkeypatch.setenv("SLEEPER_PUBLIC_URL", "https://sleeper.example")
    s = config.load()
    db = DB(s.common.db_path)
    return db, TestClient(create_app(s, db), base_url="https://sleeper.example")


def form_names(client) -> list[str]:
    page = client.get("/wants/new").text
    form = page[page.index('action="/wants"') : page.index("</form>")]
    return re.findall(r'<(?:input|textarea)[^>]*?name="([^"]+)"', form)


def phone_names(form: dict) -> list[str]:
    return [f["name"] for g in form["groups"] for f in g["fields"]]


def test_form_route_matches_fixture_and_page(env):
    _, client = env
    form = client.get("/api/v1/wants/form").json()
    assert form == json.loads((FIXTURES / "want_form.json").read_text())
    assert phone_names(form) == [n for n in form_names(client) if n not in LEFT_OUT]
    page = client.get("/wants/new").text
    for f in (f for g in form["groups"] for f in g["fields"]):
        assert str(escape(f["label"])) in page
        for word in (f["placeholder"], f["help"]):
            assert word is None or str(escape(word)) in page
    for g in form["groups"]:
        assert g["title"] is None or f"<h2>{escape(g['title'])}</h2>" in page
    assert f">{form['submit_label']}</button>" in page and form["title"] in page


def test_every_form_field_is_accepted(env):
    db, client = env
    form = client.get("/api/v1/wants/form").json()
    body = {n: "" for n in phone_names(form)} | GOOD | {"max_any": "$45", "enabled": "on"}
    r = client.post("/api/v1/wants", json=body)
    assert r.status_code == 201, r.text
    assert r.json() == {"id": r.json()["id"], "message": "Want added."}
    w = db.want(r.json()["id"])
    assert w["who"] == GOOD["who"] and w["max"] == {"any": 45.0} and w["_enabled"]


def test_added_want_shows_in_api_and_page(env):
    _, client = env
    r = client.post("/api/v1/wants", json=GOOD)  # no "enabled": an unticked box
    assert r.status_code == 201
    listed = client.get("/api/v1/wants").json()
    names = {w["name"]: w for x in listed["sets"] for w in x["wants"]}
    assert names[GOOD["who"]]["id"] == r.json()["id"] and not names[GOOD["who"]]["enabled"]
    assert GOOD["who"] in client.get("/wants").text


REFUSALS = [
    ({"set": "ZZX", "q": "x"}, "who"),
    ({"who": "Brindlewick", "q": "x"}, "set"),
    ({"q": "x"}, None),
    (GOOD | {"id": "(unclosed"}, "id"),
    (GOOD | {"need": "[z-a]"}, "need"),
    (GOOD | {"max_2": "lots"}, "max_2"),
    (GOOD | {"rawmax_any": "-3"}, "rawmax_any"),
    ({"who": "Brindlewick", "set": "ZZX"}, "q"),
]


@pytest.mark.parametrize(("body", "field"), REFUSALS)
def test_refusals_match_the_page(env, body, field):
    db, client = env
    r = client.post("/api/v1/wants", json=body)
    assert r.status_code == 400 and r.json()["field"] == field
    page = client.post("/wants", data=body | {"extra": "{}"})
    assert "This was not saved" in page.text and str(escape(r.json()["error"])) in page.text
    assert not db.wants()


def test_refusal_fixture(env):
    _, client = env
    r = client.post("/api/v1/wants", json={"who": "Brindlewick", "set": "ZZX"})
    assert r.json() == json.loads((FIXTURES / "want_refused.json").read_text())


@pytest.mark.parametrize(
    ("body", "word"),
    [
        (GOOD | {"colour": "red"}, "Unknown field: colour."),
        (GOOD | {"extra": "{}"}, "Unknown field: extra."),
        (GOOD | {"max_1": 40}, "1★ must be text."),
        (GOOD | {"enabled": True}, "Watching must be text."),
        (GOOD | {"_id": "1"}, "This adds a new want; change an existing want on its page."),
        (["who"], "The body must be a JSON object."),
    ],
)
def test_malformed_bodies(env, body, word):
    db, client = env
    r = client.post("/api/v1/wants", json=body)
    assert r.status_code == 400 and r.json()["error"] == word
    assert not db.wants()


def test_not_json(env):
    db, client = env
    r = client.post("/api/v1/wants", content=b"who=x", headers={"content-type": "application/json"})
    assert r.status_code == 400 and r.json()["error"] == "The body must be a JSON object."
    assert not db.wants()


def test_cross_site_browser_post_refused(env):
    db, client = env
    r = client.post("/api/v1/wants", json=GOOD, headers={"origin": "https://elsewhere.example"})
    assert r.status_code == 403
    r = client.post("/api/v1/wants", json=GOOD, headers={"sec-fetch-site": "cross-site"})
    assert r.status_code == 403
    assert not db.wants()


def test_the_phone_removes_a_want_and_says_which(env):
    db, client = env
    added = client.post("/api/v1/wants", json=GOOD)
    assert added.status_code == 201
    want_id = db.wants()[0]["_id"]
    gone = client.delete(f"/api/v1/wants/{want_id}")
    assert gone.status_code == 200 and gone.json() == {"message": "Removed Quillfern Lantern Moth."}
    assert not db.wants()
    assert client.delete(f"/api/v1/wants/{want_id}").status_code == 404


def test_a_stale_phone_deletion_keeps_a_card_that_moved_to_owned(env):
    db, client = env
    client.post("/api/v1/wants", json=GOOD)
    wid = db.wants()[0]["_id"]
    db.mark_owned(wid, "PSA 10 x2")
    db.set_market(wid, 50, "2026-12-16")
    before = db.owned()[wid]
    response = client.delete(f"/api/v1/wants/{wid}")
    assert response.status_code == 409 and "Owned" in response.json()["error"]
    assert db.want(wid) and db.owned()[wid] == before


def test_the_phone_switches_raw_copies_off_and_on(env):
    db, client = env
    client.post("/api/v1/wants", json={**GOOD, "rawq": "quillfern -psa", "slab_only": "on"})
    want_id = db.wants()[0]["_id"]
    assert db.want(want_id)["raw"] is False  # the form's tick
    assert client.get("/api/v1/wants").json()["sets"][0]["wants"][0]["ceilings"]["raw"] is None
    on = client.post(f"/api/v1/wants/{want_id}/raw", json={"raw": True})
    assert on.json() == {"raw": True, "message": "Raw copies too."} and "raw" not in db.want(
        want_id
    )
    db.run(
        "INSERT INTO listings (item_id, kind, want_id, title, usd, star, first_seen, last_seen, active) "
        "VALUES ('1', 'raw', ?, 'x', 1, '-', 'now', 'now', 1)",
        want_id,
    )
    off = client.post(f"/api/v1/wants/{want_id}/raw", json={"raw": False})
    assert off.json()["raw"] is False and db.want(want_id)["raw"] is False
    assert db.one("SELECT active FROM listings WHERE item_id = '1'")["active"] == 0
    assert client.post(f"/api/v1/wants/{want_id}/raw", json={"raw": "no"}).status_code == 400
    assert client.post("/api/v1/wants/999/raw", json={"raw": True}).status_code == 404


def test_wants_and_listings_say_and_filter_by_what_is_held(env):
    db, client = env
    for who in ("Quillfern Lantern Moth", "Brassle the Tin Heron", "Mossback Heron"):
        client.post("/api/v1/wants", json={**GOOD, "who": who, "enabled": "on"})
    ids = [w["_id"] for w in db.wants()]
    for want_id, state in zip(ids[1:], ("to submit", "in grading")):
        db.run(
            "INSERT INTO grading_cards (owner, want_id, state, line) VALUES ('me', ?, ?, 'x')",
            want_id,
            state,
        )
    for n, want_id in enumerate(ids):
        db.run(
            "INSERT INTO listings (item_id, kind, want_id, title, usd, star, first_seen, last_seen, "
            "active) VALUES (?, 'psa', ?, 'x', 1, '-', 'now', 'now', 1)",
            str(n),
            want_id,
        )
    wants = client.get("/api/v1/wants").json()["sets"][0]["wants"]
    assert {w["id"]: w["held"] for w in wants} == dict(zip(ids, ("none", "submit", "grading")))

    def listed(held):
        got = client.get(f"/api/v1/deals?show=all&held={held}").json()
        assert got["counts"]["kind"]["psa"] == got["total"]  # the chips count what is shown
        return sorted(d["want"]["id"] for d in got["deals"]), got["total"]

    assert listed("none") == ([ids[0]], 1) and listed("submit") == ([ids[1]], 1)
    assert listed("grading") == ([ids[2]], 1) and listed("")[1] == 3 and listed("x")[1] == 3
