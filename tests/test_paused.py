"""A want that is no longer watched has no live listings."""

import pytest
from sleeper import fresh, sweep
from test_web import BIN, ROW, FakeBrowser, env  # noqa: F401  pylint: disable=unused-import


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


VEGITO = {"set": "DBS", "who": "Vegito", "q": "vegito psa 10", "max": {"any": 1150}}
OTHER = {"set": "DBS", "who": "Gogeta", "q": "gogeta psa 10", "max": {"any": 1150}}


def _stop(db, how):
    if how == "owned":
        assert db.mark_owned(1, "PSA 10")
    else:
        db.save_want(VEGITO, 1, enabled=False)


class Meanwhile(FakeBrowser):
    """Something happens to the first want while the second is searched."""

    def __init__(self, rows, then):
        super().__init__(rows)
        self.then = then

    def search(self, url):
        if "gogeta" in url:
            self.then()
            return []
        return super().search(url)


@pytest.mark.parametrize("known", [True, False])
@pytest.mark.parametrize("how", ["owned", "paused"])
def test_a_want_stopped_during_a_sweep_stays_stopped(env, monkeypatch, how, known):  # noqa: F811
    s, db, _ = env
    for w in (VEGITO, OTHER):
        db.save_want(w)
    db.put("baseline_done", True)
    sent = []
    monkeypatch.setattr(sweep.notify, "send", lambda _u, t, *a, **k: sent.append(t) or "sent")
    if known:
        sweep.run(db, s, browser=lambda: FakeBrowser([BIN]), notify_on=False)
        assert db.one("SELECT active FROM listings")["active"] == 1
    sweep.run(db, s, browser=lambda: Meanwhile([BIN], lambda: _stop(db, how)))
    assert not sent
    assert [r["active"] for r in db.all("SELECT active FROM listings")] == [0] * known


@pytest.mark.parametrize("how", ["owned", "paused"])
def test_no_alert_for_a_want_stopped_during_the_photo_check(env, monkeypatch, how):  # noqa: F811
    s, db, _ = env
    db.save_want(VEGITO)
    db.save_want(OTHER)
    db.put("baseline_done", True)
    sent = []
    monkeypatch.setattr(sweep.notify, "send", lambda _u, t, *a, **k: sent.append(t) or "sent")

    def check(*_a):  # a sibling's listing can still move to the want: live again after the stop
        _stop(db, how)
        db.run("UPDATE listings SET active = 1")
        return 0

    monkeypatch.setattr(sweep, "slab_check", check)
    sweep.run(db, s, browser=lambda: FakeBrowser([BIN]))
    assert db.one("SELECT deal FROM listings")["deal"] == 1 and not sent


@pytest.mark.parametrize("bought", [True, False])
def test_a_want_paused_before_the_look_is_told_unless_bought_meanwhile(
    env, monkeypatch, bought  # noqa: F811
):
    s, db, _ = env
    db.save_want(VEGITO, enabled=False)
    db.save_want(OTHER, enabled=False)
    db.put("baseline_done", True)
    sent = []
    monkeypatch.setattr(sweep.notify, "send", lambda _u, t, *a, **k: sent.append(t) or "sent")
    row = {**BIN, "price": "$45.00", "text": "PSA 10 Vegito BT7-118 SPR $45.00 Free delivery"}
    source = Meanwhile([row], lambda: bought and db.mark_owned(1, "PSA 10"))
    sweep.run(db, s, browser=lambda: source, want_ids=[1, 2], trigger=fresh.TRIGGER)
    assert [t.split(":")[0] for t in sent] == ["UNDER $60"] * (not bought)
    assert len(db.all("SELECT * FROM listings WHERE active = 1")) == (not bought)
