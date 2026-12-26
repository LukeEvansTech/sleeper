"""Owned moves a want to the Owned page and stops it being searched; Want again puts it back."""

import re
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from pagetext import confirmation
from sleeper import config, owned
from sleeper.db import DB
from sleeper.web import create_app


@pytest.fixture(name="env")
def fixture_env(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    s = config.load()
    db = DB(s.common.db_path)
    return db, TestClient(create_app(s, db), base_url="http://localhost")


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
    assert "Aerith" not in client.get("/wants?view=table").text
    assert ">Have slab</span>" in client.get("/wants").text  # the cards show what is held too
    assert "Want again" in client.get(f"/wants/{aerith}").text
    assert "Owned</button>" in client.get(f"/wants/{tifa}").text
    api = {
        w["id"]: w["owned"] for x in client.get("/api/v1/wants").json()["sets"] for w in x["wants"]
    }
    assert api == {tifa: None}  # an owned card is off the phone's Wants too

    client.post(f"/wants/{aerith}/want-again")
    assert db.want(aerith)["_enabled"] is True and not db.owned()
    assert "Aerith FIN #519" in client.get("/wants").text


def test_a_grade_left_blank_is_psa_10_and_an_unknown_want_is_404(env):
    db, client = env
    w = db.save_want({"set": "FIN", "who": "Vincent", "q": "vincent psa 10"})
    client.post(f"/wants/{w}/owned", data={"grade": " "})
    assert db.owned()[w]["grade"] == "PSA 10"
    assert client.post("/wants/999/owned", data={"grade": "PSA 9"}).status_code == 404


def test_confirmation_distinguishes_printings_with_the_same_name(env):
    db, client = env
    for printing, search in (("FIN", "cloud 05"), ("FCA", "cloud 78")):
        wid = db.save_want({"set": printing, "who": "Cloud", "q": search})
        page = client.get(f"/wants/{wid}/delete").text
        assert f"Want #{wid}" in page and printing in page and search in page


def test_changing_a_printing_refuses_the_old_editor_link(env):
    db, client = env
    first = {"set": "EVA", "who": "Card", "cards": "UE15BT/EVA-1-039_p1 SR★"}
    wid = db.save_want(first)
    path = f"/wants/{wid}/delete"
    link = re.search(rf'href="({path}[^"]*)"', client.get(f"/wants/{wid}").text)[1]
    page = client.get(link)
    assert page.status_code == 200 and first["cards"] in page.text
    revised = first | {"cards": "UE15BT/EVA-1-039_p2 SR★★"}
    db.save_want(revised, wid)
    stale = client.get(link)
    assert stale.status_code == 409 and f'action="{path}"' not in stale.text
    assert revised["cards"] in client.get(path).text


def test_a_changed_printing_rule_requires_reopening_the_editor(env):
    db, client = env
    first = {"set": "FIN", "who": "Cloud", "q": "cloud", "match": "005"}
    wid = db.save_want(first)
    path = f"/wants/{wid}/delete"
    asked = confirmation(client, path)
    db.save_want(first | {"match": "078"}, wid)
    result = client.post(path, data=asked)
    assert result.status_code == 409 and f'action="{path}"' not in result.text
    assert f'href="/wants/{wid}">Review the current want' in result.text
    assert db.want(wid)["match"] == "078"


def test_delete_want_only_after_confirming_the_same_want_and_related_rows(env):
    db, client = env
    spec = {"set": "FIN", "who": "Cloud", "q": "cloud"}
    wid = db.save_want(spec)
    url = f"/wants/{wid}"
    path = f"{url}/delete"
    edit = client.get(url).text
    assert f'href="{path}?version=' in edit and f'formaction="{path}"' not in edit
    asked = confirmation(client, path)
    assert f'href="{url}">Cancel' in client.get(path).text
    assert "Cloud" in client.get(url).text and db.want(wid)
    assert client.post(path).status_code == 409
    assert client.get(f"/wants/{2**63}/delete").status_code == 404
    db.save_want(spec | {"who": "Cloud revised"}, wid)
    assert client.post(path, data=asked).status_code == 409
    second = confirmation(client, path)
    db.run(
        "INSERT INTO listings(item_id, kind, want_id, title, usd, star, first_seen, last_seen)"
        " VALUES ('1', 'raw', ?, 'Card', 3, '-', 'then', 'now')",
        wid,
    )
    db.run("INSERT INTO alerts(item_id, kind, usd) VALUES ('1', 'raw', 3), ('1', 'psa', 8)")
    refreshed = client.post(path, data=second)
    assert refreshed.status_code == 409 and f'action="{path}"' in refreshed.text
    detail = client.get(path).text
    assert "Cloud revised" in detail and "1 listing" in detail and "1 alert" in detail
    sent = confirmation(client, path)
    assert client.post(path, data=sent, follow_redirects=False).status_code == 303
    assert client.post(path, data=sent).status_code == 404
    assert not db.want(wid) and not db.all("SELECT * FROM listings")
    assert [a["kind"] for a in db.all("SELECT * FROM alerts")] == ["psa"]


def test_changing_an_owned_grade_or_quantity_invalidates_both_steps(env):
    db, client = env
    wid = db.save_want({"set": "FIN", "who": "Cloud", "q": "cloud"})
    db.mark_owned(wid, "PSA 10")
    path = f"/wants/{wid}/delete"
    link = re.search(rf'href="({path}[^"]*)"', client.get(f"/wants/{wid}").text)[1]
    old = confirmation(client, link)
    with db.tx() as conn:
        db.own(conn, wid, "PSA 10 x2")
    assert client.get(link).status_code == 409
    assert client.post(path, data=old).status_code == 409
    assert db.owned()[wid]["grade"] == "PSA 10 x2"
    fresh = re.search(rf'href="({path}[^"]*)"', client.get(f"/wants/{wid}").text)[1]
    current = client.get(fresh)
    assert current.status_code == 200 and "PSA 10 x2" in current.text


def test_deleting_an_owned_want_drops_it_from_owned(env):
    db, client = env
    w = db.save_want({"set": "FIN", "who": "Cloud", "q": "cloud psa 10"})
    db.mark_owned(w, "PSA 10")
    path = f"/wants/{w}/delete"
    assert "Owned" in client.get(path).text
    client.post(path, data=confirmation(client, path))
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
    db.run(
        "INSERT INTO sold (item_id, want_id, kind, star, usd, date, title) "
        "VALUES ('low', ?, 'psa', 'g9', 1, '2099-01-01', 'PSA 9')",
        fam,
    )
    assert owned.value(db, db.want(mixed))["n"] == 5  # a PSA 9 sale is not a PSA 10's worth
    db.save_want(db.want(two), two, enabled=True)
    assert db.want(two)["_enabled"] is False


def test_a_form_sent_back_with_an_error_offers_neither_got_it_nor_want_again(env):
    db, client = env
    w = db.save_want({"set": "FIN", "who": "Zack", "q": "zack psa 10"})
    db.mark_owned(w, "PSA 9")
    r = client.post(
        "/wants", data={"_id": str(w), "who": "Zack", "set": "FIN", "q": "zack", "extra": "{bad"}
    )
    assert "Owned</button>" not in r.text and "Want again" not in r.text
    assert db.owned()[w]["grade"] == "PSA 9"


def test_a_card_without_psa_10_sales_is_worth_its_market_price_and_copies_count(env):
    db, client = env
    sold = db.save_want({"set": "FIN", "who": "Aerith", "q": "aerith psa 10"})
    guide = db.save_want({"set": "PKM", "who": "Umbreon", "q": "umbreon psa 10"})
    nine = db.save_want({"set": "PKM", "who": "Charizard", "q": "charizard psa 10"})
    none = db.save_want({"set": "PKM", "who": "Ditto", "q": "ditto psa 10"})
    db.run(
        "INSERT INTO sold (item_id, want_id, kind, star, usd, date, title) "
        "VALUES ('s1', ?, 'psa', '', 300, '2026-11-01', 'Aerith PSA 10')",
        sold,
    )
    db.mark_owned(sold, "PSA 10")
    db.mark_owned(guide, "PSA 10 x2")
    db.mark_owned(nine, "PSA 9")
    db.mark_owned(none, "PSA 10")
    for want, usd in ((sold, 999), (guide, 1500), (nine, 200)):
        r = client.post(f"/api/owned/{want}/market", json={"usd": usd, "as_of": "2026-12-03"})
        assert r.status_code == 200
    # PSA 10 sales win over the guide; a PSA 9 never takes PSA 10 sales
    db.run(
        "INSERT INTO sold (item_id, want_id, kind, star, usd, date, title) "
        "VALUES ('s2', ?, 'psa', '', 5000, '2026-11-02', 'Charizard PSA 10')",
        nine,
    )
    page = client.get("/owned").text
    assert "$3,500" in page  # 300 + 2 x 1500 + 200
    assert "Collectr market" in page and "No price yet" in page
    assert (
        client.post(f"/api/owned/{999}/market", json={"usd": 1, "as_of": "2026-12-03"}).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/owned/{guide}/market", json={"usd": "x", "as_of": "2026-12-03"}
        ).status_code
        == 400
    )
    assert (
        client.post(f"/api/owned/{guide}/market", json={"usd": 5, "as_of": "today"}).status_code
        == 400
    )
    bad = client.post(
        f"/api/owned/{guide}/market", content=b"{", headers={"content-type": "application/json"}
    )
    assert bad.status_code == 400
    # marking it owned again keeps the market price
    db.mark_owned(guide, "PSA 10 x2")
    assert db.owned()[guide]["market_usd"] == 1500


def test_stale_owned_form_after_a_phone_claim_shows_the_saved_grade(env):
    db, client = env
    want = db.save_want({"set": "FIN", "who": "Cloud", "q": "cloud psa 10"})
    route = f"/wants/{want}/owned"
    assert client.post("/api/v1" + route, json={"grade": "PSA 8"}).status_code == 200
    stale = client.post(route, data={"grade": "PSA 10"})
    assert stale.status_code == 409 and "already owned" in stale.text and "PSA 8" in stale.text
    assert db.owned()[want]["grade"] == "PSA 8"
    assert client.post("/api/v1/wants/999/owned", json={}).status_code == 404
    assert not db.one("SELECT 1 FROM owned WHERE want_id = 999")


def test_only_one_connection_can_claim_the_same_want(env):
    db, _ = env
    want = db.save_want({"set": "FIN", "who": "Cloud", "q": "cloud psa 10"})
    db.run(
        "INSERT INTO listings (item_id, kind, want_id, title, usd, star, first_seen, last_seen)"
        " VALUES ('1', 'psa', ?, 'Cloud', 20, '', 'today', 'today')",
        want,
    )
    ready = Barrier(2)

    def claim(grade):
        ready.wait(timeout=5)
        return owned.mark(db, want, grade)

    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(claim, ("PSA 8", "PSA 10")))
    assert claims.count(None) == 1 and db.owned()[want]["grade"] in claims
    assert not db.want(want)["_enabled"]
    assert db.one("SELECT active FROM listings WHERE item_id = '1'")["active"] == 0
