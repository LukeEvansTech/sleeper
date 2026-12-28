"""Importing a want again changes its settings, not whether it is watched."""

import pytest
from sleeper import config, sweep
from sleeper.db import DB

WANT = {"set": "DBS", "who": "Vegito", "q": "vegito psa 10", "max": {"any": 900}}


@pytest.fixture(name="db")
def fixture_db(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    db = DB(config.load().common.db_path)
    sweep.load_export(db, {"wants": [WANT]})
    assert db.wants()[0]["_enabled"]  # a new want is watched
    return db


@pytest.mark.parametrize("resume", [None, "2099-01-01"])
def test_a_paused_want_stays_paused_when_it_is_imported_again(db, resume):
    want_id = db.wants()[0]["_id"]
    db.save_want(WANT | ({"resume": resume} if resume else {}), want_id, enabled=False)
    got = sweep.load_export(db, {"wants": [WANT | {"max": {"any": 950}}]})
    want = db.want(want_id)
    assert got["updated"] == 1 and want["max"] == {"any": 950}  # the rest of it is updated
    assert not want["_enabled"] and want.get("resume") == resume


def test_an_old_pause_in_the_file_does_not_pause_a_watched_want(db):
    sweep.load_export(db, {"wants": [WANT | {"resume": "2099-01-01"}]})
    want = db.wants()[0]
    assert want["_enabled"] and "resume" not in want
    # a want the file adds is paused as the file says
    sweep.load_export(db, {"wants": [WANT | {"who": "Gogeta", "resume": "2099-01-01"}]})
    assert [w["_enabled"] for w in db.wants() if w["who"] == "Gogeta"] == [0]
