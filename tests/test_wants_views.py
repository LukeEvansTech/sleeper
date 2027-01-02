"""The Wants page: a picture that opens larger, a card grid by franchise, and the way back to a row."""

import html
import io
import re
import urllib.error

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sleeper import checklists, config, export, grading
from sleeper.db import DB
from sleeper.web import create_app


def cell_class(page: str, key: str) -> str:
    """The class of a card's tile, which carries the words it is searched by too."""
    return re.findall(rf'<li class="([^"]*)" data-q="[^"]*" id="{key}">', page)[0]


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
        '<img class="thumb" loading="lazy" src="/small/a.jpg" alt="Vegito"></button>'
    ) in page  # the row draws the shrunk copy; the full file is asked for only when it is opened
    assert '<img class="zoom-full" loading="lazy" src="/refs/a.jpg" alt="Vegito">' in page
    assert 'id="fk-zoom-1" popover' in page and "fk-zoom-2" not in page  # Scar has no art
    assert "<table" in page and 'class="grid"' not in page


def test_cards_separate_the_photo_from_the_want_in_table_order(client):
    page = client.get("/wants?view=cards").text
    assert "<table" not in page
    tile = page.split('id="want-1">', 1)[1].split("</li>", 1)[0]
    photo, detail = tile.split('<a class="cell-link" href="/?want=1&amp;show=all">')
    assert 'class="ph tall"' in photo and "popover" in photo
    assert (
        '<img loading="lazy" src="/small/a.jpg" alt="Vegito">' in photo
        and '<img class="zoom-full" loading="lazy" src="/refs/a.jpg" alt="Vegito">' in photo
    )
    assert "Vegito" in detail and "<button" not in detail
    missing = page.split('id="want-2">', 1)[1].split("</li>", 1)[0]
    assert "No photo" in missing and "Scar" in missing and "popover" not in missing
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
    assert cell_class(page, f"want-{aerith}") == "cell is-closed"
    assert cell_class(page, f"want-{dion}") == "cell"
    assert cell_class(page, "card-fin-520") == "cell is-closed" and "img.example/520.jpg" in page
    assert ">Have slab</span>" in page and ">In grading</span>" in page
    mine = client.get("/wants?only=wanted").text
    assert 'id="card-fin-520"' not in mine and f'id="want-{dion}"' in mine
    bare = client.get("/wants?marks=off").text
    assert ">Have slab</span>" not in bare and 'id="card-fin-520"' in bare
    assert cell_class(bare, f"want-{aerith}") == "cell"  # the marks off: no fade either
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


def test_one_sub_set_hides_its_greyed_out_cards_until_shown_again(client, monkeypatch):
    summons = {
        "franchise": "Final Fantasy",
        "title": "FIN Summons",
        "cards": [{"set": "FIN", "n": n, "name": n} for n in ("356", "357")],
    }
    monkeypatch.setattr(checklists, "load", lambda: [SURGE, summons])
    db = DB(config.load().common.db_path)
    for who in ("Dion FIN #521", "Aerith FIN #519", "Shiva FIN #356"):
        db.save_want({"set": "FIN", "who": who, "q": "x"})
    db.mark_owned(5, "PSA 10")
    page = client.get("/wants").text
    assert page.count(">Hide greyed out</button>") == 2  # none where nothing is greyed out
    surge = "Final Fantasy/FIN Surge foils"
    r = client.post(
        "/wants/sets/greyed?sort=name", data={"name": surge, "hide": "1"}, follow_redirects=False
    )
    assert r.headers["location"] == "/wants?sort=name#Final-Fantasy/FIN-Surge-foils"
    page = client.get("/wants").text
    assert 'id="Final-Fantasy/FIN-Surge-foils"' in page and ">Show 2 greyed out</button>" in page
    assert 'id="want-4"' in page  # still wanted; the slab and the gap are gone, and still counted
    assert 'id="want-5"' not in page and 'id="card-fin-520"' not in page
    assert "<h2>FIN Surge foils · 1 of 3 held</h2>" in page
    assert 'id="card-fin-357"' in page  # the other sub-set keeps its own
    # a sub-set with nothing left to look for keeps its name and the way back
    db.run("UPDATE wants SET enabled = 0 WHERE id = 4")
    page = client.get("/wants").text
    assert 'id="want-4"' not in page and ">Show 3 greyed out</button>" in page
    assert 'data-q="FIN Surge foils">All greyed out</li>' in page
    picked = client.get("/wants?held=none").text  # My copies still lists a paused want
    assert 'id="want-4"' in picked and "greyed out" not in picked
    client.post("/wants/sets/greyed", data={"name": "Final Fantasy/FIN Summons", "hide": "1"})
    page = client.get("/wants").text  # a second one hidden leaves the first hidden
    assert 'id="card-fin-357"' not in page and 'id="card-fin-520"' not in page
    client.post("/wants/sets/greyed", data={"name": surge, "hide": "0"})
    page = client.get("/wants").text
    assert 'id="want-5"' in page and 'id="card-fin-520"' in page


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
    assert cell_class(page, "card-fic-520") == "cell" and ">In grading</span>" in page
    assert 'id="card-fic-520"' in client.get("/wants?only=wanted").text
    # once a want names that card the copy counts for it: the pill and the filters agree
    client.post("/api/import", json={"wants": [{"set": "FIN", "who": "Cloud FIC #520", "q": "c"}]})
    assert "Cloud FIC #520" in client.get("/wants?held=grading&view=table").text
    assert "Cloud FIC #520" not in client.get("/wants?held=none&view=table").text


def test_the_export_lists_the_cards_of_a_set_i_have_neither_raw_nor_graded(client, monkeypatch):
    more = [{"set": "FIN", "n": n, "name": x} for n, x in (("522", "Vivi"), ("523", "Zidane"))]
    fic = {**SURGE, "title": "FIC", "cards": [{"set": "FIC", "n": n, "name": "Yuna"} for n in "78"]}
    surge = {**SURGE, "cards": SURGE["cards"] + more}
    monkeypatch.setattr(checklists, "load", lambda: [surge, fic])
    db = DB(config.load().common.db_path)
    names = ("Aerith FIN #519", "Dion FIN #521", "Zidane FIN #523")
    client.post("/api/import", json={"wants": [{"set": "FIN", "who": x, "q": "q"} for x in names]})
    aerith, zidane = 4, 6
    db.run("INSERT INTO owned (want_id, grade) VALUES (?, 'Raw')", aerith)
    db.run("UPDATE wants SET enabled = 0 WHERE id = ?", zidane)
    db.run(  # a raw copy whose want has been removed: only its name says which card it is
        "INSERT INTO grading_cards (owner, want_id, state, line, game, name) "
        "VALUES (?, 99, ?, 'x', 'FIN', 'Vivi #0522 Surge')",
        grading.ME,
        grading.TO_SUBMIT,
    )
    page = client.get("/export").text
    assert '<option value="FIN:FIN">FIN (3)</option>' in page
    assert "FIN:FIC" not in page  # none of that sub-set is on Wanted: not one I am after
    shown = client.get("/export/missing?code=FIN:FIN")
    assert "content-disposition" not in shown.headers  # opened, not saved
    # a card never wanted, a want with no copy and a paused one, by number
    order = [shown.text.index(f">{x}<") for x in ("Cloud FIN #520", *names[1:])]
    assert order == sorted(order) and ">FIN Surge foils<" in shown.text
    assert not [x for x in ("Aerith", "Vivi", "Yuna", "Vegito") if x in shown.text]
    db.run("UPDATE owned SET grade = 'PSA 10' WHERE want_id = ?", aerith)
    assert "Aerith" not in client.get("/export/missing?code=FIN:FIN").text
    monkeypatch.setattr(export, "pdf", lambda html: b"%PDF-1.7")
    sent = client.get("/export/missing?code=FIN:FIN&format=pdf").headers
    assert 'filename="card-wants-missing-FIN-' in sent["content-disposition"]
    phone = client.get("/api/v1/missing").json()
    assert [(g["id"], len(g["cards"])) for g in phone["sets"]] == [
        ("DBS:DBS", 2),
        ("FIN:FIN", 3),
        ("FMA:FMA", 1),
    ]
    goku, cloud = phone["sets"][0]["cards"][0], phone["sets"][1]["cards"][0]
    assert goku["image"] == "/small/a.jpg" and goku["image_full"] == "/refs/a.jpg"
    assert cloud == {
        "id": "Cloud FIN #520",
        "name": "Cloud FIN #520",
        "detail": "FIN Surge foils",
        "image": "",
        "image_full": "",
        "own": None,
        "raw": None,
    }
    # one on Wanted carries what its page on the phone needs
    dion = phone["sets"][1]["cards"][1]
    assert (dion["id"], dion["own"]["label"], dion["raw"]) == ("5", "Owned", True)
    assert client.post("/api/v1/wants/5/raw", json={"raw": False}).status_code == 200
    again = client.get("/api/v1/missing").json()["sets"][1]["cards"][1]
    assert (again["id"], again["raw"]) == ("5", False)
    # holding one of a sub-set does not bring in the rest; a want for one of it does
    client.post("/api/import", json={"wants": [{"set": "FIN", "who": "Yuna FIC #7", "q": "y"}]})
    assert "Yuna FIC #8" in client.get("/export/missing?code=FIN:FIC").text
    db.run("INSERT INTO owned (want_id, grade) VALUES (7, 'PSA 10')")
    assert client.get("/export/missing?code=FIN:FIC").status_code == 404
    assert client.get("/export/missing?code=NOPE").status_code == 404
    assert not db.get(export.EXPORT_LAST, {})  # the wants' own export keeps its last choice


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
    assert '<a href="/wants?view=table#want-1">Wanted</a>' in page
    assert '<a href="/wants?set=DBS&amp;view=table#want-1">DBS</a>' in page
    cards = client.get("/?want=1&show=all").text  # a tile opens the table
    assert '<a href="/wants#want-1">Wanted</a>' in cards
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
    assert [c["image_full"] for x in dbs["sets"] for c in x["cards"]][0] == "/refs/a.jpg"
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


def test_cached_checklist_art_fills_gaps_on_the_phone_and_web(client, monkeypatch):
    cards = [dict(c, img=f"https://cards.scryfall.io/{c['n']}.jpg?1") for c in SURGE["cards"]]
    monkeypatch.setattr(checklists, "load", lambda: [dict(SURGE, cards=cards)])
    monkeypatch.setattr(checklists.time, "sleep", lambda _: None)
    ref = {"set": "FIN", "who": "Aerith FIN #519", "q": "a", "refs": ["a.jpg"]}
    bare = {"set": "FIN", "who": "Dion FIN #521", "q": "d"}
    client.post("/api/import", json={"wants": [ref, bare]})
    buf = io.BytesIO()
    Image.new("RGB", (20, 28)).save(buf, "JPEG")
    asked = []

    def fetch(url):
        asked.append(url)
        return buf.getvalue()

    def grid():
        subsets = client.get("/api/v1/wants").json()["subsets"]
        return next(f for f in subsets if f["franchise"] == "Final Fantasy")["sets"][0]["cards"]

    monkeypatch.setattr(checklists.images, "fetch", fetch)
    assert grid()[1]["image"] == cards[1]["img"] and not asked
    checklists.cache_art(config.load().refs_dir)
    checklists.cache_art(config.load().refs_dir)
    chosen, gap, wanted = grid()
    assert asked == [c["img"] for c in cards]
    assert chosen["image"] == "/small/a.jpg"
    assert gap["faded"] and gap["href"] == "https://scryfall.com/card/fin/520"
    for card in (gap, wanted):
        assert card["image"].startswith("/small/checklist-")
        assert card["image_full"] == card["image"].replace("/small/", "/refs/")
        assert client.get(card["image"]).headers["content-type"] == "image/jpeg"
        assert client.get(card["image_full"]).content == buf.getvalue()
        page = client.get("/wants").text
        assert card["image_full"] in page and f'src="{card["image"]}"' in page
    # A damaged file is repaired on the next cache run without re-fetching its neighbours.
    saved = config.load().refs_dir / gap["image_full"].split("/")[-1]
    saved.write_bytes(b"broken")
    checklists.cache_art(config.load().refs_dir)
    assert saved.read_bytes() == buf.getvalue() and asked[3:] == [cards[1]["img"]]
    cards[1]["img"] += "2"
    assert grid()[1]["image"] == cards[1]["img"]


def test_bad_checklist_picture_is_never_published(tmp_path, monkeypatch):
    card = {"set": "FIN", "n": "520", "img": "https://cards.scryfall.io/520.jpg"}
    other = dict(card, img="https://cards.scryfall.io.example/520.jpg")
    insecure = dict(card, img="http://cards.scryfall.io/520.jpg")
    monkeypatch.setattr(checklists, "load", lambda: [{"cards": [other, insecure, card]}])
    monkeypatch.setattr(checklists.time, "sleep", lambda _: None)
    asked = []
    monkeypatch.setattr(
        checklists.images, "fetch", lambda u: asked.append(u) or b"\xff\xd8\xfftruncated"
    )
    with pytest.raises(ValueError, match="FIN #520"):
        checklists.cache_art(tmp_path / "refs")
    assert asked == [card["img"]]
    assert not list((tmp_path / "refs").iterdir())


def test_cache_skips_missing_art_but_stops_on_rate_limits(tmp_path, monkeypatch):
    cards = [dict(c, img=f"https://cards.scryfall.io/{c['n']}.jpg") for c in SURGE["cards"]]
    monkeypatch.setattr(checklists, "load", lambda: [{"cards": cards}])
    monkeypatch.setattr(checklists.time, "sleep", lambda _: None)
    asked = []

    def refused(url):
        asked.append(url)
        raise urllib.error.HTTPError(url, 404 if len(asked) == 1 else 429, "error", {}, None)

    monkeypatch.setattr(checklists.images, "fetch", refused)
    with pytest.raises(urllib.error.HTTPError, match="429"):
        checklists.cache_art(tmp_path)
    assert asked == [c["img"] for c in cards[:2]]
    assert not list(tmp_path.iterdir())


def test_cards_offer_ownership_only_for_open_wants_and_find_whole_subsets(client, monkeypatch):
    monkeypatch.setattr(checklists, "load", lambda: [SURGE])
    db = DB(config.load().common.db_path)
    db.save_want({"set": "FIN", "who": "Dion FIN #521", "q": "d"})
    db.save_want({"set": "FIN", "who": "Aerith FIN #519", "q": "a"})
    db.mark_owned(5, "PSA 10")
    db.run("UPDATE wants SET enabled = 0 WHERE id = 2")
    db.run(
        "INSERT INTO listings (item_id, kind, want_id, title, usd, star, deal, first_seen, last_seen, active) "
        "VALUES ('123', 'psa', 4, 'Dion', 1, '-', 1, 'now', 'now', 1)"
    )
    page = client.get("/wants").text
    assert "1 live" in page and "1 deal" in page and ">Paused<" in page
    assert 'href="/wants/4/owned"' in page and 'href="/wants/5/owned"' not in page
    assert 'href="/wants/4/owned"' in client.get("/wants?view=table").text
    gap = page.split('id="card-fin-520">')[1].split("</li>")[0]
    assert "scryfall.com" in gap and "Mark as owned" not in gap
    for key in ("want-4", "want-5", "card-fin-520"):
        words = re.search(rf'data-q="([^"]*)" id="{key}"', page).group(1)
        assert "FIN Surge foils" in words and "of 3 held" not in words


def test_group_by_copy_keeps_the_phone_order_and_the_listings_filter(client):
    db = DB(config.load().common.db_path)
    for n, state in [(1, grading.GRADED), (2, grading.TO_SUBMIT)]:
        db.run(
            "INSERT INTO grading_cards (owner, want_id, state, line) VALUES (?, ?, ?, 'x')",
            grading.ME,
            n,
            state,
        )
        db.run(
            "INSERT INTO listings (item_id, kind, want_id, title, usd, star, first_seen, last_seen, active) "
            "VALUES (?, 'psa', ?, 'x', 1, '-', 'now', 'now', 1)",
            str(n),
            n,
        )
    page = client.get("/wants?view=table&group=held").text
    headings = [
        "<h2>To find",
        'id="want-3"',
        "<h2>To submit",
        'id="want-2"',
        "<h2>In grading",
        'id="want-1"',
    ]
    positions = [page.index(part) for part in headings]
    assert positions == sorted(positions)
    page = client.get("/wants?view=table&group=held&held=grading").text
    assert 'id="want-1"' in page and 'id="want-2"' not in page and "<h2>To find" not in page
    assert 'name="held" value="grading"' in page and 'aria-current="true">In grading' in page
    listings = client.get("/?show=all&held=grading").text
    assert '<option value="grading" selected>' in listings
    assert "/deal/1/psa" in listings and "/deal/2/psa" not in listings


def version_of(page):
    return re.search(r'name="version" value="([^"]+)"', page).group(1)


def test_quick_raw_switch_preserves_the_want_and_refuses_stale_forms(client):
    db = DB(config.load().common.db_path)
    before = {"who": "Dion", "set": "FIN", "q": "d psa", "rawq": "d -psa", "raw_max": 42}
    db.save_want(before)
    for item, kind in [("1", "raw"), ("tcg2", "raw"), ("ct3", "raw"), ("ct4", "psa"), ("5", "psa")]:
        db.run(
            "INSERT INTO listings (item_id, kind, want_id, title, usd, star, first_seen, last_seen, active) "
            "VALUES (?, ?, 4, 'x', 1, '-', 'now', 'now', 1)",
            item,
            kind,
        )
    db.run("UPDATE listings SET deal = 1 WHERE item_id = '1'")
    page = client.get("/?want=4&show=all&kind=raw&from=table").text
    assert "Graded only" in page and 'name="raw" value="off"' in page
    action = "/wants/4/raw?want=4&show=all&kind=raw&from=table"
    assert html.escape(action) in page
    off = {"raw": "off", "version": version_of(page)}
    cross = client.post(action, data=off, headers={"origin": "https://other.example"})
    assert cross.status_code == 403 and "raw" not in db.want(4)
    changed = client.post(action, data=off)
    assert changed.url.path == "/" and changed.url.params["from"] == "table"
    assert "kind" not in changed.url.params and "Raw copies too" in changed.text
    assert sorted(x["item_id"] for x in db.all("SELECT * FROM listings WHERE active")) == [
        "5",
        "ct4",
    ]
    assert db.want(4)["raw"] is False
    assert client.get("/api/v1/ended").json()["total"] == 0
    stale = client.post(action, data=off | {"raw": "on"})
    assert stale.status_code == 409 and "Nothing was saved" in stale.text
    assert db.want(4)["raw"] is False
    on = {"raw": "on", "version": version_of(changed.text)}
    assert client.post(action, data=on).status_code == 200
    assert {k: v for k, v in db.want(4).items() if not k.startswith("_")} == before
    assert client.post(action, data=off | {"raw": "x"}).status_code == 400
    assert client.post("/wants/999/raw", data=off).status_code == 404


def test_marking_owned_stops_the_card_actions_and_stale_removal(client):
    db = DB(config.load().common.db_path)
    page = client.get("/?want=1&show=all").text
    version = version_of(page)
    delete = f"/wants/1/delete?version={version}"
    assert delete in page and "Remove this want" in page
    assert "Delete this want?" in client.get(delete).text and db.want(1)
    assert "/wants/1/owned" in page and "/wants/1/explain" in page
    form = client.get("/wants/1/owned").text
    assert "Vegito" in form and 'name="grade"' in form and 'name="paid"' in form
    fields = dict(re.findall(r'type="hidden" name="([^"]+)" value="([^"]*)"', form))
    fields.update(grade="PSA 9", currency="GBP", bought_on="2026-01-10", paid="12.345")
    invalid = client.post("/wants/1/owned", data=fields)
    assert invalid.status_code == 422 and "Enter an amount" in invalid.text
    assert 'value="12.345"' in invalid.text and 'value="claim"' in invalid.text and not db.owned()
    response = client.post("/wants/1/owned", data=fields | {"paid": "12.34"})
    assert response.url.path == "/owned" and db.owned()[1]["paid_minor"] == 1234
    page = client.get("/?want=1&show=all").text
    assert "Owned · PSA 9" in page and "Want actions" not in page and "Remove this want" not in page
    assert client.get("/wants/1/owned").url.path == "/owned"
    assert client.get(delete).status_code == 409
    assert client.post("/wants/1/raw", data={"version": version, "raw": "off"}).status_code == 409
    assert client.post("/api/v1/wants/1/raw", json={"raw": False}).status_code == 409
    assert client.post("/wants/1/explain").status_code == 409
    assert client.get("/api/v1/wants/1/explain").status_code == 409
    assert db.owned()[1]["grade"] == "PSA 9" and "raw" not in db.want(1)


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
    # a view picked with the switch stays when the filters are sent
    hidden = '<input type="hidden" name="view" value="{}">'
    assert hidden.format("table") in client.get("/grading?view=table").text
    assert 'name="view"' not in client.get("/grading").text
    assert hidden.format("cards") in client.get("/?want=1&view=cards").text  # Deals may differ
    # Purchases is a view of its own, whichever way Owned opens
    bought = client.get("/owned?view=purchases").text
    assert 'aria-current="true">Purchases<' in bought and ">Table</a>" in bought
    # the table's grouping works though the address does not say table
    assert 'name="group"' in client.get("/wants").text
    # opened from a tile while Wants opens as a table, a card leads back to the tiles
    assert 'href="/?want=1&amp;show=all&amp;from=cards"' in client.get("/wants?view=cards").text
    assert "/wants?view=cards#want-1" in client.get("/?want=1&show=all&from=cards").text
    page = client.get("/settings?saved=1").text
    assert "Saved." in page and '<option value="cards" selected>' in page


def test_returned_copies_stay_out_of_missing_without_changing_grading(client, monkeypatch):
    monkeypatch.setattr(checklists, "load", lambda: [SURGE])
    db = DB(config.load().common.db_path)
    client.post("/api/import", json={"wants": [{"set": "FIN", "who": "Aerith FIN #519", "q": "a"}]})
    for owner, want, number in [
        (grading.ME, 4, "519"),
        (grading.ME, None, "520"),
        ("other", None, "521"),
    ]:
        db.run(
            "INSERT INTO grading_cards (owner, want_id, state, line, game, name) "
            "VALUES (?, ?, ?, 'x', 'FIN', ?)",
            owner,
            want,
            grading.RETURNED,
            "Card FIN #" + number,
        )
    path = "/export/missing?code=FIN:FIN"
    page = client.get(path).text
    assert "FIN #521" in page and "FIN #519" not in page and "FIN #520" not in page
    assert not checklists.loose(db)
    db.run("UPDATE grading_cards SET state=? WHERE want_id=4", grading.MOVED)
    db.run("INSERT INTO owned (want_id, grade) VALUES (4, 'Raw')")
    assert client.get(path).status_code == 404


@pytest.mark.parametrize("code", ["RFIN", "PSS5"])
def test_missing_promos_keep_their_known_print_code(client, monkeypatch, code):
    cards = [{"set": code, "name": "Promo", "n": n} for n in ("21", "22")]
    monkeypatch.setattr(checklists, "load", lambda: [SURGE, {**SURGE, "cards": cards}])
    client.post(
        "/api/import", json={"wants": [{"set": "FIN", "who": f"Promo {code} #21", "q": "a"}]}
    )
    page = client.get(f"/export/missing?code=FIN:{code}").text
    assert f"{code} #21" in page and f"{code} #22" in page
    assert export.print_set({"set": "FIN", "who": "CLOUD #564"}) == "FIN"


def test_missing_preserves_the_spelling_of_a_series_without_a_print_code(client):
    names = ["Cloud #123", "Aerith"]
    wants = [{"set": "Mixed Case", "who": name, "q": "x"} for name in names]
    client.post("/api/import", json={"wants": wants})
    page = client.get("/export/missing", params={"code": "Mixed Case:Mixed Case"})
    assert page.status_code == 200 and all(name in page.text for name in names)
