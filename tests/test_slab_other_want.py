"""A slab of the wrong language or finish is taken off that want only: another want may take it."""

from dataclasses import replace

import pytest
from sleeper import config, fresh, printings, slab, sweep
from sleeper.db import DB
from test_web import BIN, FakeBrowser

ENVY = {"set": "DBS", "who": "Envy", "q": "envy psa 10", "nostar": True}
ROW = {**BIN, "id": "444", "title": "Dragon Ball Super Envy PSA 10", "text": "Envy PSA 10 $700.00"}
PSA = {"grader": "PSA", "grade": "10", "lang": "", "foil": False, "sure": True}
PAIRS = {  # the first want takes the listing (its ceiling is the lower), the second is its own
    "language": ({}, {"lang": "japanese"}, {**PSA, "lang": "JAPANESE"}),
    "finish": ({"foil": True}, {}, PSA),
}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    s = config.load()
    s = replace(s, common=replace(s.common, llm_url="http://llm.invalid"))
    db = DB(s.common.db_path)
    db.put("baseline_done", True)
    sent = []
    monkeypatch.setattr(
        sweep.notify, "send", lambda _urls, title, *a, **k: sent.append(title) or "sent"
    )
    monkeypatch.setattr(sweep.photos, "download", lambda _src, dest: dest)
    return s, db, sent


def add(db, first, second):
    db.save_want(ENVY | {"max": {"any": 750}} | first)
    return db.save_want(ENVY | {"who": "Envy two", "max": {"any": 900}} | second)


def run(db, s, **more):
    sweep.run(db, s, browser=lambda: FakeBrowser([ROW]), **more)
    return [tuple(r) for r in db.all("SELECT want_id, active, deal FROM listings")]


@pytest.mark.parametrize("pair", PAIRS)
def test_the_other_want_takes_it_at_the_next_sweep_and_keeps_it(env, monkeypatch, pair):
    s, db, sent = env
    first, second, read = PAIRS[pair]
    monkeypatch.setattr(sweep.slab, "read", lambda *a: dict(read))
    add(db, first, second)
    assert run(db, s) == [(1, 0, 0)]
    assert not sent and not db.blocked()
    # its sale is no sale of the card the first want asks for
    assert '"unwanted"' in db.one("SELECT art FROM listings")["art"]
    for _ in range(2):
        assert run(db, s) == [(2, 1, 1)]
    assert sent == ["GOOD: Envy two PSA 10 $700"]
    assert run(db, s, want_ids=[1]) == [(2, 1, 1)]  # nor by a sweep of the first want alone
    db.save_want(db.want(1) | second | {"foil": False}, 1)  # the first want asks for it now
    assert run(db, s)[0][0] == 1


def test_with_no_other_want_it_stays_off(env, monkeypatch):
    s, db, sent = env
    monkeypatch.setattr(sweep.slab, "read", lambda *a: {**PSA, "lang": "JAPANESE"})
    db.save_want(ENVY | {"max": {"any": 750}})
    for _ in range(3):
        assert run(db, s) == [(1, 0, 0)]
    assert not sent


def test_the_look_does_not_sweep_a_paused_want_for_a_slab_taken_off_it(env, monkeypatch):
    s, db, _ = env
    monkeypatch.setattr(sweep.slab, "read", lambda *a: {**PSA, "lang": "JAPANESE"})
    db.save_want(ENVY | {"max": {"any": 750}})
    cheap = {**ROW, "price": "$45.00", "text": "Envy PSA 10 $45.00"}
    sweep.run(db, s, browser=lambda: FakeBrowser([cheap]))
    db.run("UPDATE wants SET enabled = 0")
    started = []
    fresh.look(db, s, lambda *a: started.append(a), fresh.Counter(), FakeBrowser([cheap]))
    assert not started


@pytest.mark.parametrize("more", [{"grader": "CGC"}, {"grade": "9"}])
def test_another_grader_or_a_lower_grade_is_blocked_for_every_want(env, monkeypatch, more):
    s, db, sent = env
    monkeypatch.setattr(sweep.slab, "read", lambda *a: PSA | more)
    add(db, {}, {"lang": "japanese"})
    for _ in range(2):
        assert run(db, s) == [(1, 0, 0)]
    assert db.blocked() == {"444"} and not sent


def test_a_japanese_nine_titled_a_ten_ends_up_blocked(env, monkeypatch):
    s, db, sent = env
    monkeypatch.setattr(sweep.slab, "read", lambda *a: PSA | {"lang": "JAPANESE", "grade": "9"})
    add(db, {}, {"lang": "japanese"})
    run(db, s)
    run(db, s)
    assert db.blocked() == {"444"} and not sent


def test_one_put_back_as_the_right_printing_still_goes_to_the_other_language(env, monkeypatch):
    s, db, _ = env
    monkeypatch.setattr(sweep.slab, "read", lambda *a: {**PSA, "lang": "JAPANESE"})
    add(db, {}, {"lang": "japanese"})
    db.run(
        "INSERT INTO printing_checks (item_id, want_id, basis, other, made) "
        "VALUES ('444', 1, ?, '', 0)",
        printings.KEPT,
    )
    assert run(db, s) == [(1, 0, 0)]
    assert run(db, s) == [(2, 1, 1)]


@pytest.mark.parametrize(
    "why,yes",
    [("slab says Japanese", True), (slab.NOT_FOIL, True), (slab.NO_SLAB, False), ("", False)]
    + [("slab is CGC 9", False), ("slab is PSA 9", False)],
)
def test_only_the_language_and_the_finish_leave_it_to_another_want(why, yes):
    assert slab.for_another(why) is yes
