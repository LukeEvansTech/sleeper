"""The Wants page: a picture that opens larger, a card grid by franchise, and the way back to a row."""

import re

import pytest
from fastapi.testclient import TestClient
from pagetext import plain
from sleeper import checklists, config, grading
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
        'href="/?want=1&amp;show=all" title="Vegito"><span class="ph tall">'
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
    # a want in no sub-set goes under its print set
    assert '<h2>DBS</h2><span class="muted num">2 cards</span>' in page


def test_the_view_switch_keeps_the_set_filter_and_the_set_filter_keeps_the_view(client):
    page = client.get("/wants?set=DBS&view=cards").text
    assert '<a href="/wants?set=DBS&amp;view=table">Table</a>' in page
    assert '<a href="/wants?set=DBS" aria-current="true">Cards</a>' in page
    assert '<option value="DBS" selected>DBS</option>' in page
    table = client.get("/wants?set=DBS&view=table").text
    assert '<a href="/wants?set=DBS&amp;view=table" aria-current="true">Table</a>' in table
    assert '<input type="hidden" name="view" value="table">' in table  # a filter keeps the view
    assert "Scar" not in page


@pytest.mark.parametrize("view", ["", "cards", "nonsense"])
def test_wants_open_in_cards_and_only_table_is_the_table(client, view):
    page = client.get(f"/wants?view={view}").text
    assert "<table" not in page and 'class="grid"' in page
    assert "<table" in client.get("/wants?view=table").text


SURGE = {
    "franchise": "Final Fantasy",
    "title": "FIN Surge foils",
    "cards": [
        {"set": "FIN", "n": "519", "name": "Aerith", "img": "https://img.example/519.jpg"},
        {"set": "FIN", "n": "520", "name": "Cloud", "img": "https://img.example/520.jpg"},
        {"set": "FIN", "n": "521", "name": "Dion", "img": "https://img.example/521.jpg"},
    ],
}


def test_a_sub_set_shows_whole_in_order_with_what_is_held_marked(client, monkeypatch):
    other = {
        "franchise": "Final Fantasy",
        "title": "Not chased",
        "cards": [{"set": "FIN", "n": "600", "name": "X"}],
    }
    monkeypatch.setattr(checklists, "load", lambda: [SURGE, other])
    db = DB(config.load().common.db_path)
    client.post(
        "/api/import",
        json={
            "wants": [
                {"set": "FIN", "who": "Dion FIN #521", "q": "d"},
                {"set": "FIN", "who": "Aerith FIN #0519 Surge", "q": "a"},
            ]
        },
    )
    dion, aerith = 4, 5
    db.run("INSERT INTO owned (want_id, grade) VALUES (?, 'PSA 10')", aerith)
    db.run(
        "INSERT INTO grading_cards (owner, want_id, state, line) VALUES (?, ?, ?, 'x')",
        grading.ME,
        dion,
        grading.IN_GRADING,
    )
    page = client.get("/wants").text
    assert "Not chased" not in page  # nothing in it is wanted or held
    head = "<h2>FIN Surge foils · 2 of 3 held</h2>"
    order = [
        page.index(x)
        for x in (head, f'id="want-{aerith}"', 'id="card-fin-520"', f'id="want-{dion}"')
    ]
    assert order == sorted(order) and page.index("<h2>Final Fantasy</h2>") < order[0]
    # the slab is done with, so faded, and so is the one not wanted, with Scryfall's picture; the
    # one away being graded is not
    assert f'<li class="cell is-closed" id="want-{aerith}">' in page
    assert f'<li class="cell" id="want-{dion}">' in page
    assert '<li class="cell is-closed" id="card-fin-520">' in page and "img.example/520.jpg" in page
    assert ">Have slab</span>" in page and ">In grading</span>" in page
    mine = client.get("/wants?only=wanted").text
    assert 'id="card-fin-520"' not in mine and f'id="want-{dion}"' in mine
    bare = client.get("/wants?marks=off").text
    assert ">Have slab</span>" not in bare and 'id="card-fin-520"' in bare
    assert f'<li class="cell" id="want-{aerith}">' in bare  # the marks off: no fade either
    picked = client.get("/wants?held=grading").text  # a My copies filter: no gaps
    assert f'id="want-{dion}"' in picked and 'id="card-fin-520"' not in picked
    assert head in picked and f'id="want-{aerith}"' not in picked  # the count stays the sub-set's
    table = client.get("/wants?only=wanted&view=table").text  # the same headings, open wants only
    assert table.index("FIN Surge foils · 2 of 3 held") < table.index(f'id="want-{dion}"')
    assert f'id="want-{aerith}"' not in table and ">In grading</span>" in table
    db.run("UPDATE owned SET grade = 'Raw' WHERE want_id = ?", aerith)
    client.post(
        "/api/import", json={"wants": [{"set": "FIN", "who": "Dion FIN #521 Foil", "q": "f"}]}
    )
    page = client.get("/wants").text
    assert ">Have raw</span>" in page and 'id="want-6"' in page  # raw; a second #521
    assert page.count("FIN Surge foils · 2 of 3 held") == 1


def test_a_copy_held_but_linked_to_no_want_counts_in_its_sub_set(client, monkeypatch):
    fic = {**SURGE, "cards": [{**c, "set": "FIC"} for c in SURGE["cards"]]}
    monkeypatch.setattr(checklists, "load", lambda: [fic])
    db = DB(config.load().common.db_path)
    client.post("/api/import", json={"wants": [{"set": "FIN", "who": "Dion FIC #521", "q": "d"}]})
    db.run(
        "INSERT INTO grading_cards (owner, want_id, state, line, set_name, number) "
        "VALUES (?, NULL, ?, 'x', 'Final Fantasy Commander', '0520')",
        grading.ME,
        grading.IN_GRADING,
    )
    page = client.get("/wants").text
    assert "<h2>FIN Surge foils · 1 of 3 held</h2>" in page
    assert '<li class="cell" id="card-fic-520">' in page and ">In grading</span>" in page
    assert 'id="card-fic-520"' in client.get("/wants?only=wanted").text
    # once a want names that card the copy counts for it: the pill and the filters agree
    client.post("/api/import", json={"wants": [{"set": "FIN", "who": "Cloud FIC #520", "q": "c"}]})
    assert "Cloud FIC #520" in client.get("/wants?held=grading&view=table").text
    assert "Cloud FIC #520" not in client.get("/wants?held=none&view=table").text


def test_a_want_names_its_card_by_print_set_and_number():
    assert checklists.key({"set": "FIN", "who": "Kefka FIN #0543 Borderless"}) == ("FIN", "543")
    assert checklists.key({"set": "FIN", "who": "Lulu FIC #467 Chocobo"}) == ("FIC", "467")
    assert checklists.key({"set": "FIN", "who": "Cloud #0564 Chocobo Track"}) == ("FIN", "564")
    assert checklists.key({"set": "FIN", "who": "Chocobo FIN #551a"}) == ("FIN", "551a")
    assert checklists.key({"set": "FIN", "who": "Arcane Denial RFIN #J2 Promo"}) == ("RFIN", "j2")
    assert checklists.key({"set": "FIN", "who": "Aerith PPRO #2025-3 Promo"}) == ("PPRO", "2025-3")
    assert checklists.key({"set": "DBS", "who": "Vegito"}) is None
    assert checklists.key({"set": "FIN", "who": "CLOUD #0564 Chocobo Track"}) == ("FIN", "564")


def test_a_wants_own_page_links_back_to_its_row_in_the_view_it_came_from(client):
    assert 'href="/?want=1&amp;show=all&amp;from=table"' in client.get("/wants?view=table").text
    page = client.get("/?want=1&show=all&from=table").text
    assert '<a href="/wants?view=table#want-1">Wants</a>' in page
    assert '<a href="/wants?set=DBS&amp;view=table#want-1">DBS</a>' in page
    cards = client.get("/?want=1&show=all").text  # a tile opens the table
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


def test_the_phone_gets_the_sub_sets_whole_with_the_owned_card_marked(client, monkeypatch):
    monkeypatch.setattr(checklists, "load", lambda: [SURGE])
    db = DB(config.load().common.db_path)
    client.post(
        "/api/import", json={"wants": [{"set": "FIN", "who": "Aerith FIN #0519 Surge", "q": "a"}]}
    )
    db.run("INSERT INTO owned (want_id, grade) VALUES (4, 'PSA 10')")
    got = client.get("/api/v1/wants").json()
    assert 4 not in {w["id"] for x in got["sets"] for w in x["wants"]}  # owned: not on the list
    ff = next(f for f in got["subsets"] if f["franchise"] == "Final Fantasy")
    head = ff["sets"][0]
    assert head["title"] == "FIN Surge foils · 1 of 3 held"
    assert [(c["id"], c["mark"], c["faded"]) for c in head["cards"]] == [
        (4, "Have slab", True),
        (None, "", True),
        (None, "", True),
    ]
    assert head["cards"][1]["href"] == "https://scryfall.com/card/fin/520"
    assert head["cards"][1]["image"] == "https://img.example/520.jpg"
    dbs = next(f for f in got["subsets"] if f["franchise"] != "Final Fantasy")
    assert [c["image"] for x in dbs["sets"] for c in x["cards"]][0] == "/small/a.jpg"
    assert client.get("/api/v1/wants?q=nomatch").json()["subsets"] == []
    # a search keeps the cards it names, the owned one too, and the count stays whole
    found = client.get("/api/v1/wants?q=cloud").json()["subsets"][0]["sets"][0]
    assert found["title"] == head["title"] and [c["name"] for c in found["cards"]] == [
        "Cloud FIN #520"
    ]
    aerith = client.get("/api/v1/wants?q=aerith").json()["subsets"][0]["sets"][0]
    assert aerith["cards"][0]["id"] == 4
    client.post(
        "/api/import", json={"wants": [{"set": "PKM", "who": "Cloud FIN #520 Surge", "q": "c"}]}
    )
    groups = client.get("/api/v1/wants").json()["subsets"]
    # the Pokémon want sits in FIN's sub-set: no empty heading
    assert all(f["sets"] for f in groups)


def test_settings_say_how_each_page_opens_and_the_switch_changes_one_visit(client):
    pages = {"wants": "/wants", "deals": "/", "card": "/?want=1&show=all", "ended": "/ended"}
    pages |= {"owned": "/owned", "grading": "/grading"}

    def current(path):
        return re.search(
            r'aria-label="View".*?aria-current="true">(\w+)<', client.get(path).text, re.S
        )[1]

    assert {k: current(p) for k, p in pages.items()} == {k: "Table" for k in pages} | {
        "wants": "Cards"
    }
    flipped = {k: "cards" for k in pages} | {"wants": "table"}
    got = client.post("/settings", data=flipped | {"deals": "nonsense"}, follow_redirects=False)
    assert got.headers["location"] == "/settings?saved=1"
    assert current("/") == "Table"  # a view that does not exist is not kept
    client.post("/settings", data={"deals": "cards"})  # and the rest stand
    assert {k: current(p) for k, p in pages.items()} == {k: "Cards" for k in pages} | {
        "wants": "Table"
    }
    for path in pages.values():
        for view in ("table", "cards"):
            asked = client.get(path + ("&" if "?" in path else "?") + f"view={view}").text
            assert f'aria-current="true">{view.capitalize()}<' in asked
    # a view picked with the switch stays when the filters are sent; the page's own adds nothing
    hidden = '<input type="hidden" name="view" value="{}">'
    assert hidden.format("table") in client.get("/grading?view=table").text
    assert 'name="view"' not in client.get("/grading").text
    # opened from a tile while Wants opens as a table, a card leads back to the tiles
    assert 'href="/?want=1&amp;show=all&amp;from=cards"' in client.get("/wants?view=cards").text
    assert "/wants?view=cards#want-1" in client.get("/?want=1&show=all&from=cards").text
    page = client.get("/settings?saved=1").text
    assert "Saved." in page and '<option value="cards" selected>' in page
