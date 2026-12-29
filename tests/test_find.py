"""The filter box and ?q=: one matching rule for the pages, the server and the phone, and the
Owned and Grading lists as JSON. Every card name here is made up."""

import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sleeper import api as phone_api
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
    return db, TestClient(create_app(s, db), base_url="http://localhost")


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
    "path, how",
    [
        ("/", 'data-live="head status-view filter-summary kind-field buy-field results"'),
        (
            "/?view=cards",
            'data-live="head status-view filter-summary kind-field buy-field results"',
        ),
        ("/ended?view=cards", 'data-live="head results"'),
        ("/owned", 'data-live="head results"'),
        ("/grading?view=cards", 'data-live="head results cards-1 cards-2 cards-3 cards-4 cards-5"'),
        ("/reports", 'data-live="results"'),
        ("/wants", 'data-find="wants"'),
        ("/wants?view=table", 'data-find="wants"'),
        ("/owned?view=purchases", 'data-find="purchases"'),  # a swap would lose what is typed
        ("/export", 'data-find="picks"'),
    ],
)
def test_every_list_page_has_a_search_and_what_it_names(env, path, how):
    _, client = env
    page = client.get(path + ("&" if "?" in path else "?") + "q=moth").text
    assert how in page and 'type="search"' in page
    for name in how.split('"')[1].split():
        assert f'id="{name}"' in page


@pytest.mark.parametrize(
    "path", ["/", "/ended", "/owned", "/owned?view=cards", "/grading", "/grading?view=cards"]
)
def test_a_search_that_finds_nothing_says_so_and_keeps_what_the_page_swaps(env, path):
    _, client = env
    page = client.get(path + ("&" if "?" in path else "?") + "q=zzz").text
    assert "Nothing matches “zzz”" in page and 'id="head"' in page and 'id="results"' in page


def test_a_search_that_finds_no_deal_says_the_page_holds_only_deals(env):
    _, client = env
    page = client.get("/?q=zzz&kind=raw").text
    assert "Only deals that fit the filters are searched here" in page
    assert "Search every live listing" in page and "show=all" in page
    page = client.get("/?q=zzz&set=FIN&max=50").text
    assert "Only deals that fit the filters are searched here" in page
    assert 'href="/?q=zzz&amp;show=all"' in page
    page = client.get("/?q=zzz&set=FIN&max=50&show=all").text
    assert "Only listings that fit the filters are searched here" in page
    assert 'href="/?show=all">Clear listing filters' in page
    assert "searched here" not in client.get("/?q=zzz&show=all").text


def test_saving_the_defaults_keeps_the_search(env):
    _, client = env
    form = {"psa_1star_max": "50", "raw_1star_max": "9"}
    got = client.post("/wants/defaults?q=moth", data=form, follow_redirects=False)
    assert got.headers["location"] == "/wants?q=moth"


def test_the_server_searches_the_owned_and_grading_pages(env):
    _, client = env
    for view in ("", "&view=cards"):
        page = client.get("/owned?q=heron%20BGS" + view).text
        assert 'id="own-2"' in page and 'id="own-1"' not in page
        # a grading card is found by its submission's number, which its tile does not show
        page = client.get("/grading?q=24680135" + view).text
        assert 'id="card-1"' in page and 'id="card-2"' not in page
    # entries on Purchases are not saved yet: every row is sent, and the page hides them itself
    page = client.get("/owned?view=purchases&q=heron").text
    assert 'data-q="Quillfern Lantern Moth FIN PSA 10"' in page and 'id="own-2"' in page


def test_ended_searches_past_the_rows_a_page_holds(env):
    db, client = env
    with db.tx() as c:
        for i in range(401):
            title = "Pokémon Óld Pike" if i == 400 else "Ombrel Pike PSA 10"
            c.execute(
                "INSERT INTO listings (item_id, kind, want_id, title, usd, star, deal, first_seen, "
                "last_seen, active) VALUES (?, 'psa', 3, ?, 375, '-', 1, 'x', 'x', 0)",
                (f"e{i}", title),
            )
            c.execute(
                "INSERT INTO outcomes (item_id, status, ended_at, checked_at, first_checked_at) VALUES (?, 'unsold', ?, 'x', 'x')",
                (f"e{i}", f"2026-{12 - i // 40:02d}-01T00:00:00+00:00"),
            )
    first = client.get("/ended?q=pike&view=cards").text
    assert "/deal/e400/psa" not in first and "page=2" in first
    assert "q=pike" in first and "view=cards" in first
    second = client.get("/ended?q=pike&page=2").text
    assert "/deal/e400/psa" in second and "/deal/e0/psa" not in second
    assert "401 ended deals" in second
    api = "/api/v1/ended?q=pike"
    start = client.get(api).json()
    assert start["next_offset"] == len(start["deals"]) == 400
    end = client.get(api + "&offset=400").json()
    assert [r["item_id"] for r in end["deals"]] == ["e400"]
    assert start["total"] == end["total"] == 401
    assert start["sold"] == end["sold"] and start["tally"] == end["tally"]
    assert "next_offset" not in end
    assert client.get(api + "&offset=401").json()["deals"] == []
    assert client.get(api + "&offset=-1").status_code == 422
    page = client.get("/ended?q=POKEMON%20old").text
    assert "/deal/e400/psa" in page and "/deal/e0/psa" not in page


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


def test_ended_pages_use_the_whole_listing_key_to_break_ties(env, monkeypatch):
    db, client = env
    monkeypatch.setattr(phone_api, "LISTING_LIMIT", 1)
    for kind in ("raw", "psa"):
        db.run(
            "INSERT INTO listings (item_id, kind, want_id, title, usd, star, deal, first_seen, "
            "last_seen, active) VALUES ('tied', ?, 3, 'Splash', 30, '-', 1, 'x', 'x', 0)",
            kind,
        )
    db.run(
        "INSERT INTO outcomes (item_id, status, checked_at, first_checked_at) "
        "VALUES ('tied', 'unsold', 'x', 'x')"
    )
    first = client.get("/api/v1/ended?q=splash").json()
    last = client.get(f"/api/v1/ended?q=splash&offset={first['next_offset']}").json()
    assert [r["kind"] for r in first["deals"] + last["deals"]] == ["psa", "raw"]
    assert "next_offset" not in last
