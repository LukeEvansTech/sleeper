"""A want that is no longer watched has no live listings."""

from sleeper import sweep
from test_web import ROW, FakeBrowser, env  # noqa: F401  pylint: disable=unused-import


def test_pausing_a_want_retires_its_listings(env, monkeypatch):  # noqa: F811
    s, db, client = env
    monkeypatch.setattr(sweep.notify, "send", lambda *a, **k: "sent")
    want = {"set": "DBS", "who": "Vegito", "q": "vegito psa 10", "max": {"any": 1150}}
    client.post("/api/import", json={"wants": [want]})
    sweep.run(db, s, browser=lambda: FakeBrowser([ROW]))
    live = "SELECT count(*) AS n FROM listings WHERE active = 1"
    assert db.one(live)["n"] == 1
    want_id = db.wants()[0]["_id"]
    db.save_want(want, want_id, enabled=False)  # as the want form does with Watching unticked
    assert db.one(live)["n"] == 0
    db.save_want(want, want_id, enabled=True)
    sweep.run(db, s, browser=lambda: FakeBrowser([ROW]))
    assert db.one(live)["n"] == 1  # watching again brings a listing still for sale back
    with db.tx() as c:
        db.own(c, want_id, "PSA 10")
    assert db.one(live)["n"] == 0
