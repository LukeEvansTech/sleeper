"""The filter box and ?q=: one matching rule for the pages, the server and the phone, and the
Owned and Grading lists as JSON. Every card name here is made up."""

import json
import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sleeper import config, find, grading
from sleeper.db import DB
from sleeper.web import create_app

FIXTURES = Path(__file__).parent / "fixtures" / "phone"
MOTH = "2025 Magic the Gathering Final Fantasy 0545 Quillfern Lantern Moth Borderless-Foil"
HERON = "2025 Magic the Gathering Final Fantasy 0213 Brassle the Tin Heron"


@pytest.mark.parametrize(
    "q, text, hit",
    [
        ("", "anything", True),
        ("   ", "anything", True),
        ("moth", "Quillfern Lantern Moth FIN", True),
        ("MOTH fin", "Quillfern Lantern Moth FIN", True),
        ("fin moth", "Quillfern Lantern Moth FIN", True),  # words in any order
        ("moth fic", "Quillfern Lantern Moth FIN", False),  # every word must match
        ("pokemon", "Pokémon Zephyrine", True),  # accents fold on both sides
        ("pokémon", "Pokemon Zephyrine", True),
        ("0545", "Moth · 0545", True),
        ("psa 10", "Moth PSA 10", True),
        ("lant moth", "Quillfern Lantern Moth", True),  # a word matches inside a longer one
    ],
)
def test_every_word_matches_somewhere_ignoring_case_and_accents(q, text, hit):
    assert find.matches(q, text) is hit


@pytest.fixture(name="env")
def fixture_env(tmp_path, monkeypatch):
    for name in [n for n in os.environ if n.startswith("SLEEPER_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    s = config.load()
    db = DB(s.common.db_path)
    moth = db.save_want({"set": "FIN", "who": "Quillfern Lantern Moth", "q": "quillfern moth"})
    heron = db.save_want({"set": "ZZX", "who": "Brassle the Tin Heron", "q": "brassle heron"})
    db.save_want({"set": "FIN", "who": "Ombrel Pike", "q": "ombrel pike", "cards": "SR★★"})
    db.mark_owned(moth, "PSA 10")
    db.mark_owned(heron, "BGS 9.5 x2")
    db.run("UPDATE owned SET owned_on = '2026-12-01'")
    db.set_market(heron, 120.0, "2026-11-30")
    for i, usd in enumerate((300, 340, 320)):
        db.run(
            "INSERT INTO sold (item_id, want_id, kind, star, usd, date, title) "
            "VALUES (?, ?, 'psa', '', ?, ?, 'Moth PSA 10')",
            f"s{i}",
            moth,
            usd,
            f"2026-11-0{i + 1}",
        )
    sub = grading.save_submission(
        db,
        {"ref": "24680135", "service": "Value", "sent_on": "2026-11-20", "status": "Grading"},
        None,
        None,
    )
    grading.add_cards(db, MOTH, grading.ME, sub)
    grading.add_cards(db, HERON, "Dana", None)
    grading.add_cards(db, "a box of assorted cards", grading.ME, None)
    return db, TestClient(create_app(s, db))


def fixture(name: str):
    return json.loads((FIXTURES / name).read_text())


def test_owned_json_matches_the_fixture_and_the_page(env):
    _, client = env
    got = client.get("/api/v1/owned").json()
    assert got == fixture("owned_cards.json")
    page = client.get("/owned").text
    for c in got["cards"]:
        assert c["name"] in page and c["grade"] in page
    assert got["worth_note"].replace("'", "&#39;") in page


def test_grading_json_matches_the_fixture_and_the_page(env):
    _, client = env
    got = client.get("/api/v1/grading").json()
    assert got == fixture("grading.json")
    page = client.get("/grading").text
    assert got["unsubmitted_label"] in page and got["submissions"][0]["label"] in page


def test_q_filters_the_owned_and_grading_json(env):
    _, client = env
    assert [c["name"] for c in client.get("/api/v1/owned?q=bgs").json()["cards"]] == [
        "Brassle the Tin Heron"
    ]
    assert client.get("/api/v1/owned?q=heron%20fin").json()["total"] == 0
    by_ref = client.get("/api/v1/grading?q=24680135").json()
    assert by_ref["total"] == 1 and not by_ref["unsubmitted"]
    assert [c["name"] for c in by_ref["submissions"][0]["cards"]] == ["Quillfern Lantern Moth"]
    dana = client.get("/api/v1/grading?q=dana").json()
    assert [c["owner"] for c in dana["unsubmitted"]] == ["Dana"] and dana["submissions"] == []
    assert client.get("/api/v1/grading?owner=others").json()["total"] == 1


def test_q_filters_the_wants_json(env):
    _, client = env
    got = client.get("/api/v1/wants?q=sr★★").json()
    assert [w["name"] for x in got["sets"] for w in x["wants"]] == ["Ombrel Pike"]


@pytest.mark.parametrize(
    "path", ["/", "/?view=cards", "/wants", "/ended?view=cards", "/owned", "/grading?view=cards"]
)
def test_every_list_page_has_the_box_and_keeps_q(env, path):
    _, client = env
    page = client.get(path + ("&" if "?" in path else "?") + "q=moth").text
    assert re.search(r'name="q"\s+value="moth"', page) and 'id="find-tiles"' in page


def test_q_on_deals_filters_on_the_server_so_a_cut_list_is_complete(env):
    db, client = env
    for item, title in (("l1", "Ombrel Pike PSA 10"), ("l2", "Ombrel Pike alt art PSA 10")):
        db.run(
            "INSERT INTO listings (item_id, kind, want_id, title, usd, star, first_seen, "
            "last_seen, active) VALUES (?, 'psa', 3, ?, 375, '-', 'x', 'x', 1)",
            item,
            title,
        )
    got = client.get("/api/v1/deals?show=all&q=alt%20ART").json()
    assert [d["item_id"] for d in got["deals"]] == ["l2"] and got["total"] == 1
    page = client.get("/?show=all&q=alt").text
    assert "/deal/l2/psa" in page and "/deal/l1/psa" not in page
    assert client.get("/api/v1/deals?show=all").json()["total"] == 2


def test_rows_and_tiles_carry_their_filter_text(env):
    _, client = env
    table = client.get("/grading").text
    assert re.search(r'<tr id="card-1" data-q="Quillfern Lantern Moth [^"]*24680135', table)
    cards = client.get("/owned?view=cards").text
    index = json.loads(re.search(r'id="find-tiles">(.*?)</script>', cards).group(1))
    assert index["own-2"] == "Brassle the Tin Heron ZZX BGS 9.5 x2"
