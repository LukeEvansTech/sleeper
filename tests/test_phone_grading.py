"""Submissions and grading cards changed from the phone: the server's forms, the page's own save
path behind them, and a stale save that loses nothing typed. Every card name here is made up."""

from sleeper import grading
from test_grading import SKY, fixture_env  # noqa: F401  pylint: disable=unused-import

SUBS = "/api/v1/grading/submissions"


def values(form):
    return {f["name"]: f["value"] for g in form["groups"] for f in g["fields"]}


def test_a_submission_is_added_changed_and_kept_when_the_save_is_stale(env):
    db, client = env
    form = client.get(SUBS + "/form").json()
    assert form["title"] == "New submission" and form["seen"].isdigit()
    assert values(form)["grader"] == "PSA" and values(form)["status"] == "Preparing"
    # the same fields as the website's form
    page = client.get("/grading/submissions/new").text
    assert all(f'name="{name}"' in page for name in values(form))

    new = {"grader": "PSA", "ref": "90000001", "status": "Sent", "seen": form["seen"]}
    got = client.post(SUBS, json=new)
    assert got.status_code == 201 and got.json() == {"message": "Submission added."}
    # the answer was lost and Save was pressed again
    assert client.post(SUBS, json=new).status_code == 409 and len(grading.submissions(db)) == 1
    form = client.get(SUBS + "/1/form").json()
    assert form["title"] == "PSA 90000001" and values(form)["status"] == "Sent"

    change = {"ref": "90000001", "status": "Grading", "cost": "$120.50", "seen": form["seen"]}
    assert client.post(SUBS + "/1", json=change).json() == {"message": "Submission saved."}
    stale = client.post(SUBS + "/1", json=change | {"status": "Returned"})
    assert stale.status_code == 409 and values(stale.json()["form"])["status"] == "Grading"
    row = db.one("SELECT * FROM submissions")
    assert (row["status"], row["cost"], row["grader"]) == ("Grading", 120.5, "PSA")
    again = client.post(SUBS + "/1", json=change | {"seen": stale.json()["form"]["seen"]})
    assert again.status_code == 200


def test_refused_submissions_say_why_and_change_nothing(env):
    db, client = env
    for body, status in (
        ({"status": "Lost"}, 400),
        ({"sent_on": "yesterday"}, 400),
        ({"cost": "a lot"}, 400),
        ({"cost": 12}, 400),
        ({"id": "1"}, 400),
        ([], 400),
    ):
        got = client.post(SUBS, json=body)
        assert got.status_code == status and got.json()["error"], body
    assert client.post(SUBS, content="{").status_code == 400
    assert not grading.submissions(db)
    for path in ("/1/form", "/0/form", f"/{2**70}/form", f"/-{2**70}/form"):
        assert client.get(SUBS + path).status_code == 404
    assert client.post(SUBS + "/1", json={}).status_code == 404


def test_a_card_joins_a_submission_and_keeps_its_want(env):
    db, client = env
    want = db.save_want({"set": "FIN", "who": "Sky Captain FIN #545", "q": "sky captain psa 10"})
    card = grading.to_submit(db, db.want(want))
    sub = db.run("INSERT INTO submissions (ref) VALUES ('90000001')")
    path = f"/api/v1/grading/cards/{card}"
    form = client.get(path + "/form").json()
    choice = next(f for f in form["groups"][0]["fields"] if f["name"] == "submission_id")
    assert choice["value"] == "" and choice["choices"] == [
        {"value": str(sub), "label": "PSA 90000001"}
    ]
    body = {"submission_id": str(sub), "owner": "me", "seen": form["seen"]}
    assert client.post(path, json=body).json() == {"message": "Saved."}
    row = db.one("SELECT * FROM grading_cards")
    assert (row["state"], row["submission_id"], row["want_id"]) == ("in grading", sub, want)

    stale = client.post(path, json=body | {"grade": "10"})
    assert stale.status_code == 409 and stale.json()["form"]["seen"] == "2"
    assert client.post(path, json=body | {"seen": "2", "grade": "10"}).status_code == 200
    row = db.one("SELECT * FROM grading_cards")
    assert (row["state"], row["grade"], row["want_id"]) == ("graded", "10", want)
    # the phone cannot move a card to another want, or save one that has gone
    assert client.post(path, json={"want_id": "9", "seen": "3"}).status_code == 400
    assert client.get("/api/v1/grading/cards/99/form").status_code == 404


def test_an_unread_card_still_has_a_title(env):
    db, client = env
    grading.add_cards(db, f"{SKY}\na box of assorted cards", "Sam", None)
    forms = [client.get(f"/api/v1/grading/cards/{i}/form").json() for i in (1, 2)]
    assert [f["title"] for f in forms] == ["Sky Captain, Army of One", "Card not read"]
    assert values(forms[0])["owner"] == "Sam"


def test_a_card_whose_want_was_deleted_still_saves(env):
    db, client = env
    want = db.save_want({"set": "FIN", "who": "Sky Captain FIN #545", "q": "sky captain psa 10"})
    card = grading.to_submit(db, db.want(want))
    db.run("DELETE FROM wants WHERE id = ?", want)
    path = f"/api/v1/grading/cards/{card}"
    seen = client.get(path + "/form").json()["seen"]
    assert client.post(path, json={"cert": "90000001", "seen": seen}).status_code == 200
    row = db.one("SELECT * FROM grading_cards")
    assert (row["cert"], row["want_id"]) == ("90000001", None)


def test_values_no_form_would_send_are_refused(env):
    db, client = env
    grading.add_cards(db, SKY, "me", None)
    for body in ({"seen": "²"}, {"seen": "9" * 30}, {"submission_id": "9" * 30}):
        got = client.post("/api/v1/grading/cards/1", json=body)
        assert got.status_code == 400, body
    half = client.post(SUBS, content=r'{"notes": "\ud800"}')
    assert half.status_code == 400 and not grading.submissions(db)
