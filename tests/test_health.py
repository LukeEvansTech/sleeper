"""Wants that can never match: drop reasons, the sweep tally, the ops panel and the explain view."""

import pytest
from fastapi.testclient import TestClient
from sleeper import config, health, match, sweep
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
    return s, db, TestClient(create_app(s, db))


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
    page = client.get("/ops").text
    assert "Wants that cannot match" in page and "CSM Action Point cards · AP03" in page
    assert client.get("/api/v1/wants").json()["neverMatches"] == [flagged[0]["want_id"]]


def test_a_raw_query_switched_off_is_listed_and_refused_by_the_form(env):
    _, db, client = env
    load(
        client,
        {"set": "FIN", "who": "Shiva", "q": "shiva psa 10", "rawq": "shiva -psa", "raw": False},
    )
    assert [x["who"] for x in health.raw_off(db)] == ["Shiva"]
    assert "stops it running" in client.get("/ops").text
    r = client.post(
        "/wants",
        data={
            "who": "Ifrit",
            "set": "FIN",
            "q": "ifrit",
            "rawq": "ifrit -psa",
            "extra": '{"raw": false}',
        },
    )
    assert "stops it running" in r.text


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
    assert out["notes"] and len(out["searches"]) == 1  # the raw search is off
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


def test_a_card_two_enabled_wants_search_for_is_listed_once_with_both(env):
    _, db, client = env
    kaworu = {"set": "EVA", "match": "kaworu"}
    load(
        client,
        {**kaworu, "who": "Kaworu 039 SR", "cards": "UE15BT/EVA-1-039_p1 SR★"},
        {**kaworu, "who": "2-star 039 SR", "cards": "UE15BT/EVA-1-039_p1 SR★"},
        {**kaworu, "who": "Kaworu 039 SR2", "cards": "UE15BT/EVA-1-039_p2 SR★★"},
        # a family listing bare numbers covers each print split out of it
        {"set": "EVA", "who": "Unit 00 family", "match": "00", "cards": "081, 082"},
        {"set": "EVA", "who": "Unit 00 · 081", "match": "00", "cards": "EVA-1-081_p1"},
        # the promo is another print of 079 than the booster parallel
        {"set": "EVA", "who": "DMS promo 079", "match": "dms", "cards": "UEPR/EVA-1-079 UR"},
        {"set": "EVA", "who": "DMS 079 SR", "match": "dms", "cards": "UE15BT/EVA-1-079_p1 SR★"},
        {"set": "FMA", "who": "AP01 starter", "match": "ap", "cards": "UE09ST/FMA-1-AP01 AP"},
        {"set": "FMA", "who": "AP01 promo", "match": "ap", "cards": "UEPR/FMA-AP01 AP"},
        # chosen art and unticked art narrow a bare number to the prints they name
        {
            "set": "FMA",
            "who": "Ed 091 p1",
            "match": "ed",
            "cards": "091",
            "refs": ["UE09BT_FMA-1-091_p1.jpg"],
        },
        {
            "set": "FMA",
            "who": "Ed 091 p2",
            "match": "ed",
            "cards": "091",
            "refs": ["UE09BT_FMA-1-091_p2.jpg"],
        },
        {
            "set": "EVA",
            "who": "Unit 02 family",
            "match": "02",
            "cards": "083",
            "skip": ["UE15BT_EVA-1-083_p1.jpg"],
        },
        {"set": "EVA", "who": "Unit 02 · 083", "match": "02", "cards": "UE15BT/EVA-1-083_p1"},
        # a Japanese want is another listing than an English one
        {"set": "EVA", "who": "Rei 071 JP", "match": "rei", "cards": "071", "lang": "japanese"},
        {"set": "EVA", "who": "Rei 071", "match": "rei", "cards": "071"},
        # the same number in another set is another card
        {"set": "FMA", "who": "Ed 090", "match": "edward", "cards": "090"},
        {"set": "CSM", "who": "Denji 090", "match": "denji", "cards": "090"},
        {"set": "EVA", "who": "Off copy", "match": "kaworu", "cards": "UE15BT/EVA-1-039_p2"},
    )
    off = next(w["_id"] for w in db.wants() if w["who"] == "Off copy")
    db.run("UPDATE wants SET enabled = 0 WHERE id = ?", off)
    dupes = {d["card"]: sorted(x["who"] for x in d["wants"]) for d in health.duplicates(db)}
    assert dupes == {
        "EVA 039": ["2-star 039 SR", "Kaworu 039 SR"],
        "EVA 081": ["Unit 00 family", "Unit 00 · 081"],
    }
    assert "Cards wanted twice" in client.get("/ops").text
    assert len(client.get("/api/v1/wants").json()["duplicateCards"]) == 2
