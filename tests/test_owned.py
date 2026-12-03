"""Got it moves a want to the Owned page and stops it being searched; Want again puts it back."""

import pytest
from fastapi.testclient import TestClient
from sleeper import config, owned
from sleeper.db import DB
from sleeper.web import create_app


@pytest.fixture(name="env")
def fixture_env(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    s = config.load()
    db = DB(s.common.db_path)
    return db, TestClient(create_app(s, db))


def test_got_it_moves_a_want_to_owned_and_want_again_brings_it_back(env):
    db, client = env
    aerith = db.save_want({"set": "FIN", "who": "Aerith FIN #519", "q": "aerith 519 psa 10"})
    tifa = db.save_want({"set": "FIN", "who": "Tifa FIN #520", "q": "tifa 520 psa 10"})
    for i, usd in enumerate((300, 340, 320)):
        db.run(
            "INSERT INTO sold (item_id, want_id, kind, star, usd, date, title) "
            "VALUES (?, ?, 'psa', '', ?, ?, 'Aerith PSA 10')",
            f"s{i}",
            aerith,
            usd,
            f"2026-11-0{i + 1}",
        )

    r = client.post(f"/wants/{aerith}/owned", data={"grade": "PSA 10"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/owned"
    assert db.want(aerith)["_enabled"] is False
    assert db.owned()[aerith]["grade"] == "PSA 10"
    page = client.get("/owned").text
    assert "Aerith FIN #519" in page and "$320" in page and "Tifa" not in page
    assert [w["who"] for w in owned.unowned(db)] == ["Tifa FIN #520"]
    assert "Aerith" not in client.get("/wants").text
    assert "Want again" in client.get(f"/wants/{aerith}").text
    assert "Got it" in client.get(f"/wants/{tifa}").text
    api = {
        w["id"]: w["owned"] for x in client.get("/api/v1/wants").json()["sets"] for w in x["wants"]
    }
    assert api == {aerith: "PSA 10", tifa: None}

    client.post(f"/wants/{aerith}/want-again")
    assert db.want(aerith)["_enabled"] is True and not db.owned()
    assert "Aerith FIN #519" in client.get("/wants").text


def test_a_grade_left_blank_is_psa_10_and_an_unknown_want_is_404(env):
    db, client = env
    w = db.save_want({"set": "FIN", "who": "Vincent", "q": "vincent psa 10"})
    client.post(f"/wants/{w}/owned", data={"grade": " "})
    assert db.owned()[w]["grade"] == "PSA 10"
    assert client.post("/wants/999/owned", data={"grade": "PSA 9"}).status_code == 404


def test_deleting_an_owned_want_drops_it_from_owned(env):
    db, client = env
    w = db.save_want({"set": "FIN", "who": "Cloud", "q": "cloud psa 10"})
    db.mark_owned(w, "PSA 10")
    client.post(f"/wants/{w}/delete")
    assert not db.owned() and "Cloud" not in client.get("/owned").text


def test_an_owned_print_is_valued_on_its_own_star_bucket_and_stays_off_after_an_import(env):
    db, _ = env
    fam = db.save_want({"set": "EVA", "who": "Kaworu", "match": "kaworu"})
    two = db.save_want(
        {
            "set": "EVA",
            "who": "Kaworu 039 SR2",
            "match": "kaworu",
            "family": fam,
            "cards": "UE15BT/EVA-1-039_p2 SR★★",
        }
    )
    sales = [("2", 900)] + [("1", 100 + i) for i in range(4)]
    for i, (star, usd) in enumerate(sales):
        db.run(
            "INSERT INTO sold (item_id, want_id, kind, star, usd, date, title) "
            "VALUES (?, ?, 'psa', ?, ?, ?, 'Kaworu PSA 10')",
            f"k{i}",
            fam,
            star,
            usd,
            f"2026-11-1{i}",
        )
    db.mark_owned(two, "PSA 10")
    assert owned.value(db, db.want(two))["usd"] == 900
    promo = db.save_want(
        {
            "set": "EVA",
            "who": "Kaworu promo",
            "match": "kaworu",
            "family": fam,
            "cards": "UEPR/EVA-1-039 UR",
        }
    )
    assert owned.value(db, db.want(promo)) is None  # no unstarred sale yet
    mixed = db.save_want(
        {
            "set": "EVA",
            "who": "Kaworu 039 both",
            "match": "kaworu",
            "family": fam,
            "cards": "UE15BT/EVA-1-039_p1 SR★, UE15BT/EVA-1-039_p2 SR★★",
        }
    )
    assert owned.value(db, db.want(mixed))["n"] == 5  # two rarities: every sale counts
    db.save_want(db.want(two), two, enabled=True)
    assert db.want(two)["_enabled"] is False


def test_a_form_sent_back_with_an_error_offers_neither_got_it_nor_want_again(env):
    db, client = env
    w = db.save_want({"set": "FIN", "who": "Zack", "q": "zack psa 10"})
    db.mark_owned(w, "PSA 9")
    r = client.post(
        "/wants", data={"_id": str(w), "who": "Zack", "set": "FIN", "q": "zack", "extra": "{bad"}
    )
    assert "Got it" not in r.text and "Want again" not in r.text
    assert db.owned()[w]["grade"] == "PSA 9"
