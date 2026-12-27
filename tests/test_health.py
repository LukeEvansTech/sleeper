"""Wants that can never match: drop reasons, the sweep tally, the ops panel and the explain view."""

import json
import re
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from sleeper import config, health, match, photos, sweep
from sleeper.db import DB
from sleeper.web import create_app


def row(item_id, title, text=""):
    return {"id": item_id, "title": title, "price": "$100.00", "text": text or f"{title} $100.00"}


AP03 = row("1", "2026 Union Arena Chainsaw Man EN ACTION POINT #AP03 FOIL PSA 10 GEM MINT")
AP03_JP = row("2", "PSA 10 Union Arena Chainsaw Man Action Point AP03", "Located in Japan")


class FakeSource:
    def __init__(self, rows):
        self.rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def search(self, url):
        return [] if "LH_Sold" in url else self.rows

    def item_photos(self, _item_id):
        return []


@pytest.fixture(name="env")
def fixture_env(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    s = config.load()
    db = DB(s.common.db_path)
    monkeypatch.setattr(sweep.notify, "send", lambda *a, **k: "sent")
    return s, db, TestClient(create_app(s, db), base_url="http://localhost")


def test_why_dropped_names_the_rule_and_keep_agrees():
    w = {"set": "CSM", "who": "AP", "q": "chainsaw man psa 10", "need": r"\bap0?3\b"}
    cases = {
        "words": ({**w, "match": "CSM Action Point cards"}, "psa", AP03),
        "need": ({**w, "need": r"\bap0?4\b"}, "psa", AP03),
        "seller": (w, "psa", AP03_JP),
        "grade": (w, "psa", row("3", "Union Arena Chainsaw Man Action Point AP03 PSA 9")),
        "graded": ({**w, "nostar": True}, "raw", AP03),
        "unstarred": (w, "raw", row("4", "Union Arena Chainsaw Man Action Point AP03 NM")),
    }
    for want, (spec, kind, r) in cases.items():
        assert match.why_dropped(spec, kind, r["title"], r["text"]) == want
        assert match.keep(spec, kind, r["title"], r["text"]) is False
        assert want in match.REASONS
    assert match.why_dropped(w, "psa", AP03["title"], AP03["text"]) is None


def load(client, *wants):
    client.post("/api/import", json={"wants": list(wants), "pop": {"fetched": "x", "rows": []}})


def test_partial_search_is_left_out_of_the_tally_for_this_want(env, monkeypatch):
    s, db, client = env
    base = {"set": "CSM", "q": "action point psa 10"}
    load(client, {**base, "who": "AP03"}, {**base, "who": "AP04", "match": "AP04"})

    def unreadable(_row):
        raise ValueError("no number")

    monkeypatch.setattr(match, "terms", unreadable)
    run_id = sweep.run(db, s, browser=lambda: FakeSource([AP03]))
    assert db.one("SELECT status FROM runs WHERE id = ?", run_id)["status"] == "success"
    [tally] = db.all("SELECT * FROM want_runs WHERE run_id = ?", run_id)
    assert tally["returned"] == 1 and tally["kept"] == 0
    assert json.loads(tally["reasons"]) == {"words": 1}


def test_a_want_that_keeps_nothing_for_a_missing_word_is_flagged_after_three_sweeps(env):
    s, db, client = env
    base = {"set": "CSM", "q": "union arena chainsaw man psa 10 action point", "max": {"any": 420}}
    load(
        client,
        {**base, "who": "CSM Action Point cards · AP03", "match": "CSM Action Point cards"},
        {**base, "who": "Reze AP03", "need": r"\bap0?3\b"},
        # every copy for sale is from Japan: nothing to keep, but nothing wrong with the want
        {**base, "who": "AP03 Japanese only", "q": "chainsaw man japan ap03 psa 10"},
    )
    rows = [AP03, AP03_JP]

    def jp_only(url):
        return [AP03_JP] if "japan" in url else rows

    src = FakeSource(rows)
    src.search = lambda url: [] if "LH_Sold" in url else jp_only(url)
    for _ in range(3):
        assert health.never_matches(db) == []  # not before the third sweep
        sweep.run(db, s, browser=lambda: src)
    flagged = health.never_matches(db)
    assert [x["who"] for x in flagged] == ["CSM Action Point cards · AP03"]
    assert flagged[0]["words"] == "CSM Action Point cards" and flagged[0]["reasons"]["words"] >= 3
    page = client.get("/runs").text
    assert "Wants that cannot match" in page and "CSM Action Point cards · AP03" in page
    assert client.get("/api/v1/wants").json()["neverMatches"] == [flagged[0]["want_id"]]
    for path in ("/wants", "/wants?view=table"):
        assert client.get(path).text.count("Never matches") == 1


def test_graded_only_is_a_choice_the_form_keeps_and_no_longer_a_warning(env):
    _, db, client = env
    load(
        client,
        {"set": "FIN", "who": "Shiva", "q": "shiva psa 10", "rawq": "shiva -psa", "raw": False},
    )
    assert "Wants that cannot match" not in client.get("/runs").text
    want_id = db.wants()[0]["_id"]
    page = client.get(f"/wants/{want_id}").text
    assert re.search(r'name="slab_only"[^>]*checked', page) and '"raw"' not in page
    form = {
        "who": "Shiva",
        "set": "FIN",
        "q": "shiva psa 10",
        "rawq": "shiva -psa",
        "enabled": "on",
    }
    form["_id"] = str(want_id)
    client.post("/wants", data=form)  # unticked: raw copies again
    assert "raw" not in db.want(want_id)
    client.post("/wants", data=form | {"slab_only": "on"})
    assert db.want(want_id)["raw"] is False
    client.post("/wants", data=form)
    assert "raw" not in db.want(want_id)


def test_explain_says_why_each_row_was_dropped(env):
    _, db, client = env
    load(
        client,
        {
            "set": "CSM",
            "who": "AP03",
            "q": "chainsaw man psa 10",
            "match": "CSM cards",
            "rawq": "x",
            "raw": False,
        },
    )
    w = db.wants()[0]
    out = health.explain(w, FakeSource([AP03, AP03_JP]), set(), {})
    assert out["notes"] == [health.RAW_OFF_NOTE] and len(out["searches"]) == 1  # raw search off
    assert not any(w in health.RAW_OFF_NOTE for w in ("rawq", '"raw"', "false"))
    reasons = [r["reason"] for r in out["searches"][0]["rows"]]
    assert reasons == ["words", "words"] and out["searches"][0]["kept"] == 0
    assert out["searches"][0]["rows"][0]["why"] == match.REASONS["words"]
    # without Browse API keys the endpoint says so rather than starting a browser
    assert client.get(f"/api/v1/wants/{w['_id']}/explain").status_code == 503
    assert client.get("/api/v1/wants/999/explain").status_code == 404


def test_a_row_without_a_price_is_dropped_not_kept():
    w = {"set": "CSM", "who": "AP", "q": "chainsaw man psa 10"}
    t = health.tally(w, {"psa": [{**AP03, "price": ""}, AP03]}, set())
    assert t == [{"kind": "psa", "returned": 2, "kept": 1, "reasons": {"price": 1}}]


def test_a_search_the_want_no_longer_runs_is_not_flagged(env):
    _, db, client = env
    load(client, {"set": "FIN", "who": "Shiva", "q": "shiva psa 10"})
    wid = db.wants()[0]["_id"]
    words = [{"kind": "raw", "returned": 5, "kept": 0, "reasons": {"words": 5}}]
    for run_id in (1, 2, 3):
        health.record(db, run_id, wid, words)
    assert health.never_matches(db) == []  # the want has no raw query any more


@pytest.mark.parametrize(
    "aliases, expected",
    [
        ([], ""),
        (["Minas Morgul", "Cabal Coffers"], "Minas Morgul or Cabal Coffers"),
        (["Éowyn, Shieldmaiden", "Fire // Ice"], "Éowyn or Fire"),
    ],
)
def test_never_matches_shows_only_required_words(env, aliases, expected):
    _, db, _ = env
    wid = db.save_want({"set": "LTC", "who": "A card", "q": "query", "magic_names": aliases})
    for run_id in (1, 2, 3):
        health.record(
            db, run_id, wid, [{"kind": "psa", "returned": 1, "kept": 0, "reasons": {"words": 1}}]
        )
    assert health.never_matches(db)[0]["words"] == expected


def test_changing_a_want_clears_its_tallies(env):
    _, db, client = env
    load(client, {"set": "CSM", "who": "AP03", "q": "chainsaw man psa 10", "match": "CSM cards"})
    w = db.wants()[0]
    words = [{"kind": "psa", "returned": 5, "kept": 0, "reasons": {"words": 5}}]
    for run_id in (1, 2, 3):
        health.record(db, run_id, w["_id"], words)
    assert len(health.never_matches(db)) == 1
    db.save_want(w, w["_id"])  # the same settings saved again: still flagged
    assert len(health.never_matches(db)) == 1
    db.save_want({k: v for k, v in w.items() if k != "match"}, w["_id"])
    assert health.never_matches(db) == []


def test_a_print_two_enabled_wants_take_is_listed_once_with_both(env):
    s, db, client = env
    (s.refs_dir / photos.PRINTS).mkdir(parents=True, exist_ok=True)
    catalogue = ["039_p1", "039_p2", "081", "081_p1", "083_p1", "083_p2", "071_p1"]
    for n in catalogue:
        (s.refs_dir / photos.PRINTS / f"UE15BT_EVA-1-{n}.png").touch()
    (s.refs_dir / photos.PRINTS / "UE15BT_EVA-1-090_p1.jpg").touch()  # no art beside it
    eva = {"set": "EVA", "match": "eva"}
    load(
        client,
        {**eva, "who": "Kaworu 039 SR", "cards": "UE15BT/EVA-1-039_p1 SR★"},
        {**eva, "who": "2-star 039 SR", "cards": "UE15BT/EVA-1-039_p1 SR★"},
        {**eva, "who": "Kaworu 039 SR2", "cards": "UE15BT/EVA-1-039_p2 SR★★"},
        # a number on its own takes its parallels and promos, not the plain booster print
        {**eva, "who": "Unit 00 family", "cards": "081"},
        {**eva, "who": "Unit 00 · 081", "cards": "UE15BT/EVA-1-081_p1"},
        {**eva, "who": "Unit 00 plain", "cards": "UE15BT/EVA-1-081"},
        # an unticked print is not taken
        {**eva, "who": "Unit 02 family", "cards": "083", "skip": ["UE15BT_EVA-1-083_p1.png"]},
        {**eva, "who": "Unit 02 · 083", "cards": "UE15BT/EVA-1-083_p1"},
        # a Japanese want is another listing than an English one
        {**eva, "who": "Rei 071 JP", "cards": "UE15BT/EVA-1-071_p1", "lang": "japanese"},
        {**eva, "who": "Rei 071", "cards": "UE15BT/EVA-1-071_p1"},
        {**eva, "who": "Asuka 090 family", "cards": "090"},
        {**eva, "who": "Asuka 090", "cards": "UE15BT/EVA-1-090_p1"},
        # art chosen by name whose file is only in the catalogue
        {**eva, "who": "Rei 071 by art", "cards": "", "refs": ["UE15BT_EVA-1-071_p1.jpg"]},
        {**eva, "who": "Off copy", "cards": "UE15BT/EVA-1-039_p2"},
    )
    off = next(w["_id"] for w in db.wants() if w["who"] == "Off copy")
    db.run("UPDATE wants SET enabled = 0 WHERE id = ?", off)
    dupes = {
        d["card"]: sorted(x["who"] for x in d["wants"]) for d in health.duplicates(db, s.refs_dir)
    }
    assert dupes == {
        "UE15BT_EVA-1-039_p1": ["2-star 039 SR", "Kaworu 039 SR"],
        "UE15BT_EVA-1-081_p1": ["Unit 00 family", "Unit 00 · 081"],
        "UE15BT_EVA-1-071_p1": ["Rei 071", "Rei 071 by art"],
        "UE15BT_EVA-1-090_p1": ["Asuka 090", "Asuka 090 family"],
    }
    assert "Cards wanted twice" in client.get("/runs").text
    assert len(client.get("/api/v1/wants").json()["duplicateCards"]) == 4


def test_web_search_check_shares_the_phone_results_without_sweeping(env, monkeypatch):
    s, db, client = env
    load(client, {"set": "CSM", "who": "AP", "q": "chainsaw psa", "rawq": "raw"})
    assert client.post("/wants/1/explain").status_code == 503
    assert client.post("/wants/999/explain").status_code == 404
    # a reload after a search asks for the page without its form
    again = client.get("/wants/1/explain?q=x", follow_redirects=False)
    assert again.headers["location"] == "/?want=1&show=all"
    client = TestClient(
        create_app(replace(s, ebay_client_id="test", ebay_client_secret="test"), db),
        base_url="http://localhost",
    )
    db.save_want({"who": "Another", "q": "another"})
    db.run(
        "INSERT INTO listings (item_id, kind, want_id, title, usd, star, first_seen, last_seen, active) "
        "VALUES ('1', 'psa', 2, 'x', 1, '-', 'now', 'now', 1)"
    )
    rows = [AP03, AP03_JP, row("3", "<script>bad()</script>")]
    source = FakeSource(rows)
    source.search = lambda url: None if "raw" in url else rows
    monkeypatch.setattr(health, "BrowseAPI", lambda *_: source)
    page = client.post("/wants/1/explain").text
    phone = client.get("/api/v1/wants/1/explain").json()
    assert "3 found, 1 kept" in page and "The search failed" in page
    assert "Filed under want #2" in page and phone["searches"][0]["rows"][1]["why"] in page
    assert "Dropped" in page and "Kept" in page and "&lt;script&gt;bad()" in page
    assert "0 found" not in page
    source.search = lambda url: []
    assert client.post("/wants/1/explain").text.count("0 found, 0 kept") == 2
    assert db.one("SELECT count(*) AS n FROM listings WHERE active")["n"] == 1
    assert not db.all("SELECT * FROM runs") and not db.all("SELECT * FROM alerts")
