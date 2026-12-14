"""The Wants page: a picture that opens larger, a card grid by franchise, and the way back to a row."""

import pytest
from fastapi.testclient import TestClient
from pagetext import plain
from sleeper import config, grading
from sleeper.db import DB
from sleeper.web import create_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    monkeypatch.setenv("SLEEPER_PUBLIC_URL", "https://sleeper.example")
    s = config.load()
    c = TestClient(create_app(s, DB(s.common.db_path)), base_url="https://sleeper.example")
    c.put("/api/refs/a.jpg", content=b"x" * 2000)
    wants = [
        {"set": "DBS", "who": "Vegito", "q": "v", "refs": ["a.jpg"]},
        {"set": "FMA", "who": "Scar", "q": "s"},
        {"set": "DBS", "who": "Goku", "q": "g", "refs": ["a.jpg"]},
    ]
    c.post("/api/import", json={"wants": wants})
    return c


def test_a_wants_picture_opens_larger_and_one_without_stays_plain(client):
    page = client.get("/wants?view=table").text
    assert '<tr id="want-1" ' in page and '<tr id="want-2" ' in page
    assert (
        '<button class="zoom" type="button" popovertarget="fk-zoom-1" aria-label="Enlarge Vegito">'
        '<img class="thumb" loading="lazy" src="/refs/a.jpg" alt="Vegito"></button>'
    ) in page
    assert 'id="fk-zoom-1" popover' in page and "fk-zoom-2" not in page  # Scar has no art
    assert "<table" in page and 'class="grid"' not in page


def test_the_cards_view_shows_pictures_only_grouped_by_franchise_in_the_tables_order(client):
    page = client.get("/wants?view=cards").text
    assert "<table" not in page and "popover" not in page  # a click opens the want, not the picture
    assert (
        '<li class="cell" id="want-1"><a class="cell-link" '
        'href="/?want=1&amp;show=all&amp;view=cards" title="Vegito"><span class="ph tall">'
        '<img loading="lazy" src="/refs/a.jpg" alt="Vegito"></span></a></li>'
    ) in page
    words = plain(page)
    assert "Vegito" not in words and "Goku" not in words  # names only in alt and title
    assert '<span class="no-ph">Scar</span>' in page  # no picture: the name, not a blank
    table = client.get("/wants?view=table").text
    order = [
        table.index(f'id="want-{n}"') for n in (3, 1, 2)
    ]  # no card number: by name inside a set
    assert order == sorted(order)
    order = [
        page.index(f'id="want-{n}"') for n in (3, 1, 2)
    ]  # no card number: by name inside a set
    assert order == sorted(order)
    first, second = "<h2>Dragon Ball Super</h2>", "<h2>Fullmetal Alchemist</h2>"
    assert page.index(first) < page.index('id="want-1"') < page.index(second)
    assert first + '<span class="muted num">2 wants</span>' in page


def test_the_view_switch_keeps_the_set_filter_and_the_set_filter_keeps_the_view(client):
    page = client.get("/wants?set=DBS&view=cards").text
    assert '<a href="/wants?set=DBS&amp;view=table">Table</a>' in page
    assert '<a href="/wants?set=DBS" aria-current="true">Cards</a>' in page
    assert '<a href="/wants?set=FMA&amp;view=cards">FMA</a>' in page
    table = client.get("/wants?set=DBS&view=table").text
    assert '<a href="/wants?set=DBS&amp;view=table" aria-current="true">Table</a>' in table
    assert "Scar" not in page


@pytest.mark.parametrize("view", ["", "cards", "nonsense"])
def test_wants_open_in_cards_and_only_table_is_the_table(client, view):
    page = client.get(f"/wants?view={view}").text
    assert "<table" not in page and 'class="grid"' in page
    assert "<table" in client.get("/wants?view=table").text


def test_the_cards_come_in_the_same_parts_as_the_table(client):
    DB(config.load().common.db_path).run(
        "INSERT INTO grading_cards (owner, want_id, state, line) VALUES (?, 1, ?, 'x')",
        grading.ME,
        grading.TO_SUBMIT,
    )
    for view in ("", "?view=table"):
        page = client.get("/wants" + view).text
        nothing, submit = page.index(">Nothing held<"), page.index(">To submit</h")
        assert nothing < page.index('id="want-2"') < submit < page.index('id="want-1"')


def test_a_wants_own_page_links_back_to_its_row_in_the_view_it_came_from(client):
    page = client.get("/?want=1&show=all").text
    assert '<a href="/wants?view=table#want-1">Wants</a>' in page
    assert '<a href="/wants?set=DBS&amp;view=table#want-1">DBS</a>' in page
    cards = client.get("/?want=1&show=all&view=cards").text
    assert '<a href="/wants#want-1">Wants</a>' in cards
    assert '<a href="/wants?set=DBS#want-1">DBS</a>' in cards


def test_a_want_paused_for_days_comes_back_on_its_own(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    monkeypatch.setenv("SLEEPER_PUBLIC_URL", "https://sleeper.example")
    s = config.load()
    db = DB(s.common.db_path)
    client = TestClient(create_app(s, db), base_url="https://sleeper.example")
    form = {"who": "Magikarp", "set": "PKM", "q": "magikarp psa 10", "extra": "{}", "enabled": "on"}
    r = client.post("/wants", data=form | {"pause_days": "x"})
    assert "whole number of days" in r.text
    r = client.post("/wants", data=form | {"pause_days": "30"}, follow_redirects=False)
    want_id = int(r.headers["location"].rsplit("/", 1)[1])
    w = db.want(want_id)
    assert not w["_enabled"] and w["resume"] > "2026"
    assert f"Paused until {w['resume']}" in client.get("/wants?view=table").text
    db.watched()
    assert not db.want(want_id)["_enabled"]  # not due yet
    db.run("UPDATE wants SET spec = json_set(spec, '$.resume', '2026-01-01') WHERE id = ?", want_id)
    db.watched()
    w = db.want(want_id)
    assert w["_enabled"] and "resume" not in w


def test_the_edit_form_carries_a_grade_buckets_ceiling_in_the_advanced_box(client):
    spec = {"set": "DUNE", "who": "Duncan Idaho", "q": "d psa", "grades": "any"}
    client.post("/api/import", json={"wants": [spec | {"max": {"g9": 50, "any": 300}}]})
    page = client.get("/wants/4").text
    assert "g9" in page and "Duncan Idaho" in page  # saved back through the box, not dropped
    assert "g9" not in client.get("/wants/1").text
