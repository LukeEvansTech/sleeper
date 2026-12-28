"""Cards in grading: PSA's lines read into parts, one card per line, Move to Owned only for Luke's
graded cards and only once. Every card name here is made up."""

import re
import sqlite3

import pytest
from fastapi.testclient import TestClient
from pagetext import confirmation
from sleeper import __main__ as cli
from sleeper import config, grading, grading_web
from sleeper.db import DB
from sleeper.web import create_app

SKY = "2025 Magic the Gathering Final Fantasy 0545 Sky Captain, Army of One Character Borderless-Surge Foil"
TIDE = "2025 Magic the Gathering Final Fantasy Commander 0213 Tide Runner Character Borderless-Surge Foil"
CLOUD = "2025 Magic the Gathering Final Fantasy Through the Ages 0042 Cloud Walker"
OWL = "2025 Magic the Gathering Avatar: the Last Airbender 0320 Owl Keeper, Librarian Field Notes Borderless-Foil"
BAD = "a box of assorted cards"


@pytest.fixture(name="env")
def fixture_env(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    s = config.load()
    db = DB(s.common.db_path)
    return db, TestClient(create_app(s, db), base_url="http://localhost")


def test_the_parser_reads_psa_lines_into_parts():
    assert grading.parse_line(SKY) == {
        "year": "2025",
        "game": "Magic the Gathering",
        "set_name": "Final Fantasy",
        "number": "0545",
        "name": "Sky Captain, Army of One",
        "variant": "Character Borderless-Surge Foil",
    }
    assert grading.parse_line(TIDE)["set_name"] == "Final Fantasy Commander"
    assert grading.parse_line(OWL)["variant"] == "Field Notes Borderless-Foil"
    assert grading.parse_line(OWL)["name"] == "Owl Keeper, Librarian"
    cloud = grading.parse_line(CLOUD)
    assert (cloud["name"], cloud["variant"], cloud["number"]) == ("Cloud Walker", "", "0042")
    assert set(grading.parse_line(BAD).values()) == {""}
    assert set(grading.parse_line("2025 Magic the Gathering Final Fantasy 0545").values()) == {""}
    other = grading.parse_line("1999 Pocket Beasts Base 0058 Spark Mouse Holo")
    assert (other["game"], other["set_name"], other["name"]) == (
        "Pocket Beasts Base",
        "",
        "Spark Mouse Holo",
    )


def test_lines_are_kept_as_written_duplicates_and_unreadable_ones_too(env):
    db, _ = env
    added, unread = grading.add_cards(db, f"{SKY}\n\n{SKY}\n{BAD}\n", "me", None)
    assert (len(added), unread) == (3, 1)
    rows = db.all("SELECT line, name FROM grading_cards ORDER BY id")
    assert [r["line"] for r in rows] == [SKY, SKY, BAD] and rows[2]["name"] == ""


def test_a_card_finds_its_want_by_set_and_number_only_when_it_is_the_only_one(env):
    db, _ = env
    sky = db.save_want({"set": "FIN", "who": "Sky Captain FIN #545", "q": "sky captain 545 psa 10"})
    db.save_want({"set": "TLA", "who": "Owl Keeper", "q": "owl keeper 320 psa 10"})
    db.save_want({"set": "TLA", "who": "Owl Keeper again", "cards": "320"})
    grading.add_cards(db, "\n".join([SKY, TIDE, OWL]), "me", None)
    got = [r["want_id"] for r in db.all("SELECT want_id FROM grading_cards ORDER BY id")]
    assert got == [sky, None, None]  # Commander is another set; two Owl wants is no match


def test_the_page_has_a_table_a_state_filters_sorts_and_marks_other_owners(env):
    db, client = env
    sub = db.run("INSERT INTO submissions (ref, status) VALUES ('90000001', 'Grading')")
    grading.add_cards(db, SKY, "me", sub)
    grading.add_cards(db, CLOUD, "Sam", None)
    page = client.get("/grading").text
    assert page.index("Sky Captain") < page.index("Cloud Walker")  # as added
    by_name = client.get("/grading?sort=name").text
    assert by_name.index("Cloud Walker") < by_name.index("Sky Captain")
    # a table for each state, in the order a card moves through them, and no State column
    db.run("UPDATE grading_cards SET state = 'graded', grade = '10' WHERE owner = 'Sam'")
    assert [grading_web.SORTS["grade"]({"grade": g}) for g in ("10", "9.5", "8", "")] == [
        -10,
        -9.5,
        -8,
        1,
    ]
    page = client.get("/grading").text
    assert page.index("<h2>In grading") < page.index("<h2>Graded") and "<th>State</th>" not in page
    assert '<a href="/grading/submissions/1">PSA 90000001</a> <small>Grading</small>' in page
    assert ">Sam<" in page and "2 cards" in page and 'href="/grading"' in page
    mine = client.get("/grading?owner=mine").text
    assert "Sky Captain" in mine and "Cloud Walker" not in mine
    assert "Sky Captain" not in client.get("/grading?owner=others").text
    assert "No cards match" in client.get("/grading?state=done").text


def test_a_card_linked_to_a_want_shows_its_picture_to_enlarge(env):
    db, client = env
    (config.load().refs_dir / "sky-captain.jpg").write_bytes(b"x")
    wid = db.save_want({"set": "FIN", "who": "Sky Captain", "q": "x", "refs": ["sky-captain.jpg"]})
    c = card_of(db)
    db.run("UPDATE grading_cards SET want_id = ? WHERE id = ?", wid, c["id"])
    for path in ("/grading", f"/grading/cards/{c['id']}"):
        page = client.get(path).text
        assert (
            'src="/refs/sky-captain.jpg"' in page and f'popovertarget="fk-zoom-g{c["id"]}"' in page
        )
    for path in ("/grading", "/grading?view=cards"):  # a list draws the shrunk copy
        page = client.get(path).text
        assert 'src="/small/sky-captain.jpg" alt="Sky Captain, Army of One">' in page
        assert 'class="zoom-full" loading="lazy" src="/refs/sky-captain.jpg"' in page


def test_adding_cards_from_the_form(env):
    db, client = env
    sub = db.run("INSERT INTO submissions (ref) VALUES ('90000002')")
    r = client.post(
        "/grading/cards",
        data={"cards": f"{SKY}\n{BAD}", "owner": " ", "submission_id": str(sub)},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert "Added 2 cards. 1 could not be read" in client.get(r.headers["location"]).text
    rows = db.all("SELECT owner, submission_id FROM grading_cards")
    assert {(x["owner"], x["submission_id"]) for x in rows} == {("me", sub)}


def card_of(db, line=SKY, owner="me"):
    grading.add_cards(db, line, owner, None)
    return db.one("SELECT * FROM grading_cards ORDER BY id DESC LIMIT 1")


def test_editing_a_card_and_a_stale_edit_is_refused(env):
    db, client = env
    c = card_of(db)
    form = {"version": str(c["version"]), "owner": "me", "grade": "10", "cert": "12345678"}
    r = client.post(f"/grading/cards/{c['id']}", data=form, follow_redirects=False)
    assert r.status_code == 303
    now = db.one("SELECT * FROM grading_cards WHERE id = ?", c["id"])
    assert (now["grade"], now["state"], now["version"]) == ("10", "graded", 2)
    again = client.post(f"/grading/cards/{c['id']}", data=form | {"grade": "9"})
    assert again.status_code == 409 and "changed since the page was loaded" in again.text
    assert db.one("SELECT grade FROM grading_cards WHERE id = ?", c["id"])["grade"] == "10"
    bad = client.post(f"/grading/cards/{c['id']}", data=form | {"version": "2", "declared": "lots"})
    assert bad.status_code == 400 and "Declared value must be a number." in bad.text


def test_confirmation_names_the_exact_grading_card_and_printing(env):
    db, client = env
    for line in (SKY, SKY.replace("0545", "0795")):
        card = card_of(db, line)
        page = client.get(f"/grading/cards/{card['id']}/delete").text
        assert f"Card #{card['id']}" in page and line in page


def test_confirmation_includes_the_set_for_a_want_marked_to_submit(env):
    db, client = env
    for printing in ("FIN", "FCA"):
        wid = db.save_want({"set": printing, "who": "Cloud", "q": "cloud"})
        client.post(f"/wants/{wid}/to-submit", data={"grade": ""})
        card = db.one("SELECT id FROM grading_cards WHERE want_id = ?", wid)
        page = client.get(f"/grading/cards/{card['id']}/delete").text
        assert f"Cloud · {printing}" in page


def test_deleting_a_card_and_a_stale_delete_is_refused(env):
    db, client = env
    c = card_of(db)
    url = f"/grading/cards/{c['id']}"
    path = f"{url}/delete"
    source = f"{path}?version={c['version']}"
    assert f'href="{source}"' in client.get(url).text
    assert client.get(f"/grading/cards/{2**63}/delete").status_code == 404
    fields = confirmation(client, source)
    assert f'href="{url}">Cancel' in client.get(path).text
    assert client.get(url).status_code == 200
    form = {"version": "1", "owner": "me", "grade": "10"}
    assert client.post(url, data=form, follow_redirects=False).status_code == 303
    stale = client.get(source)
    assert stale.status_code == 409 and grading.STALE in stale.text
    assert f'action="{path}"' not in stale.text
    assert client.post(path, data=fields).status_code == 409
    fresh = confirmation(client, f"{path}?version=2")
    assert client.post(path, data={"version": "2"}).status_code == 409
    assert client.post(path, data=fresh, follow_redirects=False).status_code == 303
    assert not db.all("SELECT 1 FROM grading_cards")
    assert client.post(path, data=fresh).status_code == 404
    assert client.get(f"/grading/cards/{c['id']}").status_code == 404


def test_submissions_are_added_edited_and_a_stale_edit_is_refused(env):
    db, client = env
    form = {
        "ref": "90000003",
        "service": "Value",
        "sent_on": "2026-11-30",
        "status": "Sent",
        "cost": "45",
    }
    assert client.post("/grading/submissions", data=form, follow_redirects=False).status_code == 303
    sub = db.one("SELECT * FROM submissions")
    assert (sub["grader"], sub["status"], sub["cost"]) == ("PSA", "Sent", 45)
    edit = form | {"id": str(sub["id"]), "version": "1", "status": "Grading"}
    assert client.post("/grading/submissions", data=edit, follow_redirects=False).status_code == 303
    stale = client.post("/grading/submissions", data=edit | {"status": "Assembly"})
    assert stale.status_code == 409
    assert db.one("SELECT status FROM submissions")["status"] == "Grading"
    assert client.post("/grading/submissions", data=form | {"status": "Lost"}).status_code == 400


def graded(db, owner="me", grade="10", line=SKY, want=True):
    c = card_of(db, line, owner)
    wid = db.save_want({"set": "FIN", "who": "Sky Captain FIN #545", "q": "x"}) if want else None
    db.run(
        "UPDATE grading_cards SET grade = ?, state = 'graded', want_id = ? WHERE id = ?",
        grade,
        wid,
        c["id"],
    )
    return c["id"], wid


def test_move_to_owned_puts_the_card_on_owned_once(env):
    db, client = env
    cid, wid = graded(db)
    r = client.post(f"/grading/cards/{cid}/owned", data={"version": "1"}, follow_redirects=False)
    assert r.status_code == 303
    assert db.owned()[wid]["grade"] == "PSA 10" and db.want(wid)["_enabled"] is False
    assert db.one("SELECT state FROM grading_cards WHERE id = ?", cid)["state"] == "moved"
    twice = client.post(f"/grading/cards/{cid}/owned", data={"version": "1"})
    assert twice.status_code == 409 and db.owned()[wid]["grade"] == "PSA 10"


def test_a_second_copy_counts_up_and_another_grade_is_refused(env):
    db, _ = env
    cid, wid = graded(db)
    grading.move_to_owned(db, cid, 1)
    two = card_of(db)
    db.run(
        "UPDATE grading_cards SET grade = '10', state = 'graded', want_id = ? WHERE id = ?",
        wid,
        two["id"],
    )
    grading.move_to_owned(db, two["id"], 1)
    assert db.owned()[wid]["grade"] == "PSA 10 x2"
    nine = card_of(db)
    db.run(
        "UPDATE grading_cards SET grade = '9', state = 'graded', want_id = ? WHERE id = ?",
        wid,
        nine["id"],
    )
    with pytest.raises(grading.Refused, match="already owned"):
        grading.move_to_owned(db, nine["id"], 1)
    assert db.one("SELECT state FROM grading_cards WHERE id = ?", nine["id"])["state"] == "graded"


@pytest.mark.parametrize(
    ("owner", "grade", "want", "said"),
    [
        ("Sam", "10", True, "Only your own cards move to Owned."),
        ("me", "", True, "Record the grade"),
        ("me", "10", False, "Link the card to a want first"),
    ],
)
def test_move_to_owned_is_refused_with_a_sentence(env, owner, grade, want, said):
    db, client = env
    cid, _ = graded(db, owner=owner, grade=grade, want=want)
    if not grade:
        db.run("UPDATE grading_cards SET state = 'in grading' WHERE id = ?", cid)
    r = client.post(f"/grading/cards/{cid}/owned", data={"version": "1"})
    assert r.status_code == 409 and said in r.text and not db.owned()


def test_the_wants_page_marks_and_filters_by_my_copies(env):
    db, client = env
    sky = db.save_want({"set": "FIN", "who": "Sky Captain FIN #545", "q": "sky captain 545 psa 10"})
    db.save_want({"set": "TLA", "who": "Owl Keeper", "q": "owl keeper 320 psa 10"})
    grading.add_cards(db, SKY, "me", None)  # in grading, linked to the Sky Captain want
    assert grading_web.held(db, [])[0] == {sky: "In grading"}
    page = client.get("/wants?view=table").text
    assert "In grading</span>" in page and "Owl Keeper" in page
    # the table goes by franchise and sub-set, as the cards do
    heads = ("<h2>Final Fantasy", "Sky Captain FIN", "<h2>Avatar", "Owl Keeper")
    assert [page.index(x) for x in heads] == sorted(page.index(x) for x in heads)
    none = client.get("/wants?held=none").text
    assert "Owl Keeper" in none and "Sky Captain FIN" not in none
    away = client.get("/wants?held=grading").text
    assert "Sky Captain FIN" in away and "Owl Keeper" not in away
    assert "Sky Captain FIN" not in client.get("/wants?held=submit").text
    assert ">In grading<" in client.get("/wants?view=cards").text  # the tile's caption
    db.run("UPDATE grading_cards SET owner = 'Sam'")  # someone else's copy is not mine
    assert grading_web.held(db, [])[0] == {}


def test_a_want_marked_to_submit_is_on_grading_until_it_joins_a_submission(env):
    db, client = env
    wid = db.save_want({"set": "FIN", "who": "Sky Captain FIN #545", "q": "x"})
    r = client.post(f"/wants/{wid}/to-submit", data={"grade": ""}, follow_redirects=False)
    assert r.status_code == 303
    c = db.one("SELECT * FROM grading_cards")
    assert (c["state"], c["want_id"], c["owner"]) == ("to submit", wid, "me")
    assert "To submit" in client.get(r.headers["location"]).text
    assert "Sky Captain" in client.get("/grading?state=submit").text
    assert "Sky Captain" not in client.get("/grading?state=grading").text
    assert db.want(wid)["_owned"] is None  # still wanted
    form = {"version": "1", "owner": "me", "want_id": str(wid)}
    client.post(f"/grading/cards/{c['id']}", data=form)
    assert db.one("SELECT state FROM grading_cards")["state"] == "to submit"
    sub = grading.save_submission(db, {"ref": "90000009"}, None, None)
    client.post(
        f"/grading/cards/{c['id']}", data=form | {"version": "2", "submission_id": str(sub)}
    )
    assert db.one("SELECT state FROM grading_cards")["state"] == "in grading"
    assert client.post("/wants/999/to-submit").status_code == 404


def test_a_cross_site_post_is_refused(env):
    db, client = env
    c = card_of(db)
    r = client.post(
        f"/grading/cards/{c['id']}/delete",
        data={"version": "1"},
        headers={"sec-fetch-site": "cross-site"},
    )
    assert r.status_code == 403 and db.all("SELECT 1 FROM grading_cards")


def test_the_tables_arrive_on_a_database_from_before(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as c:
        c.executescript(
            "CREATE TABLE wants (id INTEGER PRIMARY KEY AUTOINCREMENT, spec TEXT NOT NULL,"
            " enabled INTEGER NOT NULL DEFAULT 1, created TEXT NOT NULL DEFAULT '',"
            " updated TEXT NOT NULL DEFAULT '');"
            "CREATE TABLE owned (want_id INTEGER PRIMARY KEY, grade TEXT NOT NULL,"
            " owned_on TEXT NOT NULL DEFAULT '');"
            """INSERT INTO wants (spec) VALUES ('{"set": "FIN", "who": "Old"}');"""
        )
    db = DB(path)
    assert [w["who"] for w in db.wants()] == ["Old"]
    grading.add_cards(db, SKY, "me", None)
    assert db.one("SELECT version, state FROM grading_cards")["state"] == "in grading"


def test_the_import_command_counts_and_dry_run_stores_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    f = tmp_path / "cards.txt"
    f.write_text(f"{SKY}\n{SKY}\n{BAD}\n", encoding="utf-8")
    assert cli.main(["grading", "import", str(f), "--dry-run"]) == 0
    assert capsys.readouterr().out.strip() == "would add 3, unparsed 1"
    db = DB(config.load().common.db_path)
    assert not db.all("SELECT 1 FROM grading_cards")
    assert (
        cli.main(["grading", "import", str(f), "--owner", "Sam", "--submission", "90000004"]) == 0
    )
    out = capsys.readouterr().out
    assert out.strip() == "added 3, unparsed 1, pictures fetched 0" and "Sky" not in out
    cli.main(["grading", "import", str(f), "--submission", "90000004"])
    assert db.one("SELECT count(*) AS n FROM grading_cards")["n"] == 6
    assert db.one("SELECT count(*) AS n FROM submissions")["n"] == 1


def test_a_refused_save_keeps_the_returned_tick_as_it_was_sent(env):
    db, client = env
    grading.add_cards(db, SKY, "me", None)
    path, bad = "/grading/cards/1", {"version": 1, "owner": "me", "declared": "abc"}

    def ticked(page):
        box = re.search(r'<input[^>]*name="returned"[^>]*>', page.text)
        return " checked" in box[0]

    refused = client.post(path, data=bad | {"returned": "on"})
    assert refused.status_code == 400 and ticked(refused)
    assert "<b>In grading</b>" in refused.text  # the heading says what is stored
    client.post(path, data=bad | {"declared": "5", "returned": "on"})
    assert ticked(client.get(path))
    refused = client.post(path, data=bad | {"version": 2})  # unticked, and the amount refused
    assert refused.status_code == 400 and not ticked(refused)
