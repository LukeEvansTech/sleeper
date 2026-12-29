"""The run ledger and sweep lock: one sweep at a time, a failed read is a failed run, a restart
that missed a sweep runs one, and the ledger never waits on the sweep's own open transaction."""

# pylint: disable=redefined-outer-name,missing-function-docstring  # fixtures by name; test names say it
import html
import sqlite3
import threading

import pytest
from fastapi.testclient import TestClient
from fieldkit import runs
from fieldkit import scheduler as fk_scheduler
from sleeper import config, health, sweep
from sleeper.db import DB
from sleeper.web import create_app

ROW = {
    "id": "1",
    "title": "PSA 10 Vegito BT7-118 SPR Dragon Ball Super",
    "price": "$700.00",
    "text": "PSA 10 Vegito BT7-118 SPR $700.00 +$5.64 delivery ",
    "img": "https://i.ebayimg.com/images/g/1/s-l140.jpg",
}


class Browser:
    """Answers each search from ``answer(call_number)``: rows, or None for a search that failed."""

    def __init__(self, answer):
        self.answer, self.calls = answer, 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def search(self, url):
        self.calls += 1
        return [] if "LH_Sold" in url else self.answer(self.calls)

    def item_photos(self, _item_id):
        return []


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    monkeypatch.setenv("SLEEPER_PUBLIC_URL", "https://sleeper.example")
    monkeypatch.setattr(sweep.notify, "send", lambda *a, **k: "sent")
    s = config.load()
    db = DB(s.common.db_path)
    TestClient(create_app(s, db), base_url="https://sleeper.example").post(
        "/api/import",
        json={
            "wants": [
                {"set": "DBS", "who": "Vegito", "q": "vegito psa 10", "max": {"any": 1150}},
                {"set": "DBS", "who": "Gogeta", "q": "gogeta psa 10", "max": {"any": 900}},
            ]
        },
    )
    return s, db


def sweep_with(db, s, answer, **kw):
    return sweep.run(db, s, browser=lambda: Browser(answer), **kw)


def test_a_sweep_is_recorded_with_its_source(env):
    s, db = env
    run_id = sweep_with(db, s, lambda _n: [ROW])
    row = db.one("SELECT * FROM runs WHERE id = ?", run_id)
    assert (row["status"], row["listings"], row["trigger"]) == ("success", 1, "schedule")
    assert row["searches"] > 0 and row["finished"]
    assert runs.coverage(db, run_id) == ["eBay: ok, 1 listing"]
    assert runs.last_success(db, "status = 'success' AND searches > 0") > 0


@pytest.mark.parametrize("selection", [{"only": "Vegito"}, {"want_ids": [1]}])
def test_a_subset_with_no_explicit_trigger_cannot_count_as_a_full_sweep(env, selection):
    s, db = env
    run_id = sweep_with(db, s, lambda _n: [], notify_on=False, **selection)
    row = db.one("SELECT * FROM runs WHERE id = ?", run_id)
    assert row["trigger"] in health.PART
    assert row["status"] == "success" and row["searches"] > 0
    assert not runs.last_success(db, health.DELIVERED)


def test_every_search_failing_is_a_failed_run_not_an_empty_success(
    env,
):
    s, db = env
    run_id = sweep_with(db, s, lambda _n: None)
    row = db.one("SELECT * FROM runs WHERE id = ?", run_id)
    assert row["status"] == "failed" and row["listings"] == 0
    assert runs.coverage(db, run_id) == ["eBay: FAILED (every search failed)"]
    assert runs.last_success(db, "status = 'success' AND searches > 0") == 0


def test_some_searches_failing_stays_a_success_but_says_it_was_cut_short(
    env,
):
    s, db = env
    run_id = sweep_with(db, s, lambda n: [ROW] if n == 1 else None)
    row = db.one("SELECT status, failed FROM runs WHERE id = ?", run_id)
    assert row["status"] == "success" and row["failed"] != "[]"
    assert runs.coverage(db, run_id) == ["eBay: ok, 1 listing, cut short"]


def test_a_crash_inside_the_sweep_is_recorded_as_an_error(env, monkeypatch, caplog):
    s, db = env

    def boom(*_a, **_k):
        raise RuntimeError("disk on fire")

    told = []
    monkeypatch.setattr(sweep, "rate", boom)
    monkeypatch.setattr(sweep.notify, "send", lambda *a, **k: told.append((a[1:5], k["collapse"])))
    run_id = sweep_with(db, s, lambda _n: [ROW])
    row = db.one("SELECT status, error FROM runs WHERE id = ?", run_id)
    assert row["status"] == "failed" and row["error"] == f"RuntimeError (run {run_id})"
    client = TestClient(create_app(s, db), base_url="https://sleeper.example")
    for route in ("/runs", "/api/v1/runs"):
        answer = client.get(route)
        assert answer.status_code == 200 and "RuntimeError" in answer.text
        assert "disk on fire" not in answer.text
    assert "disk on fire" not in caplog.text and "disk on fire" not in str(told)
    # it says so at once: the error's name only, never its message
    words = ("Problem: the sweep crashed", "RuntimeError", "https://sleeper.example/runs")
    assert told == [((*words, "Open the runs"), "sweep-crashed")]
    sweep_with(db, s, lambda _n: [ROW], notify_on=False)  # a quiet sweep crashes quietly
    assert len(told) == 1


def test_two_sweeps_cannot_overlap_and_a_cut_off_one_is_marked_interrupted(
    env,
):
    s, db = env
    stale = db.run("INSERT INTO runs (status) VALUES ('running')")
    inside, release = threading.Event(), threading.Event()
    refused = []

    def answer(_n):
        inside.set()
        assert release.wait(10)
        return [ROW]

    first = threading.Thread(target=sweep_with, args=(db, s, answer))
    first.start()
    try:
        assert inside.wait(10)
        refused.append(sweep_with(db, s, lambda _n: [ROW]))  # another thread, same process
        refused.append(
            sweep.run(DB(s.common.db_path), s, browser=lambda: Browser(lambda _n: [ROW]))
        )
        assert runs.busy(db)
    finally:
        release.set()
        first.join(30)
    assert refused == [False, False] and all(r is False for r in refused)
    assert not runs.busy(db)
    assert db.one("SELECT status FROM runs WHERE id = ?", stale)["status"] == "interrupted"
    assert db.one("SELECT count(*) AS n FROM runs WHERE status = 'success'")["n"] == 1


def test_a_restart_after_a_missed_sweep_runs_one(env, monkeypatch):
    s, db = env
    started = []
    monkeypatch.setattr(fk_scheduler, "start", lambda *a, **k: None)
    monkeypatch.setattr(
        sweep, "run", lambda *a, **k: started.append(k["trigger"]) or threading.Event().set()
    )

    def boot():
        create_app(s, db, start_scheduler=True)
        for t in threading.enumerate():
            if t.name != "MainThread" and t.daemon and t.is_alive():
                t.join(5)

    db.run("INSERT INTO runs (started, status) VALUES ('2000-01-01 00:00:00', 'success')")
    # a sweep of some cards since then does not stand for the full one that was missed
    for part in health.PART:
        db.run("INSERT INTO runs (status, trigger) VALUES ('success', ?)", part)
    boot()
    assert started == ["catch-up"]
    # a sweep that has just started needs no catching up, and a cut-off one does not count
    db.run("INSERT INTO runs (status) VALUES ('success')")
    boot()
    assert started == ["catch-up"]


def test_the_ledger_never_writes_while_the_sweeps_own_transaction_is_open(env, monkeypatch):
    """A second connection writing under an open write transaction waits on it; with a short busy
    timeout that is an immediate "database is locked", which would turn the run into an error."""
    s, db = env
    real = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: real(*a, **{**k, "timeout": 0.3}))
    # the control: this is what the failure looks like
    with db.tx() as c:
        c.execute("INSERT INTO kv (key, value) VALUES ('held', '1')")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            runs.start(db)
    run_id = sweep_with(db, s, lambda _n: [ROW])
    row = db.one("SELECT status, error FROM runs WHERE id = ?", run_id)
    assert (row["status"], row["error"]) == ("success", None)


class Spent(Browser):
    """eBay's daily limit came up during the sweep."""

    why = "eBay's daily limit is reached"


def test_a_sweep_ebay_cut_off_says_what_it_did_and_is_not_a_success(env, monkeypatch):
    s, db = env
    told, answer = [], ["sent"]

    def send(*a, **_k):
        if a[1].startswith("Problem"):
            told.append(a[1:3])
        return answer[0]

    def cut(**k):
        return sweep.run(db, s, browser=lambda: Spent(lambda n: [ROW] if n == 1 else None), **k)

    monkeypatch.setattr(sweep.notify, "send", send)
    cut(notify_on=False)  # neither a sweep told to be quiet nor one of some wants alerts
    cut(want_ids=[w["_id"] for w in db.wants()])
    assert not told
    answer[0] = "failed: a channel refused the message"
    cut()
    answer[0] = "sent"
    cut()  # the alert that did not leave is tried again
    row = db.one("SELECT * FROM runs WHERE id = ?", cut())
    did = "eBay's daily limit is reached. 1 of 2 searches done, 1 listing checked."
    assert (row["status"], row["listings"], row["error"]) == (
        "partial",
        1,
        f"Stopped early: {did}",
    )
    assert runs.coverage(db, row["id"]) == ["eBay: ok, 1 listing, cut short"]
    assert not runs.last_success(db, health.DELIVERED)  # the cluster still hears of a run of these
    title, body = told[0]
    assert len(told) == 2 and title == "Problem: the sweep stopped early"
    assert body.startswith(f"{did} Next sweep ") and " None" not in body
    # every place that names the last sweep says the same
    http = TestClient(create_app(s, db), base_url="https://sleeper.example")
    said = http.get("/api/v1/deals").json()["last_sweep"]
    assert said["listings"] == 1 and said["note"].startswith(f"Stopped early: {did} Next sweep ")
    phone = http.get("/api/v1/status").json()["last_run"]
    assert (phone["status"], phone["error"]) == ("partial", f"Stopped early: {did}")
    home, ran = (html.unescape(http.get(path).text) for path in ("/", "/runs"))
    assert row["error"] in ran
    assert home.count(row["error"]) == 1 and "Next sweep " in home  # said once, not twice
    sweep_with(db, s, lambda _n: [ROW])
    assert http.get("/api/v1/deals").json()["last_sweep"]["note"] is None
    cut()  # one got to its end, so this one is news again
    assert len(told) == 3


def test_a_tcgplayer_read_does_not_make_a_refused_sweep_look_cut_short(env, monkeypatch):
    s, db = env

    def collect(_w, _blocked, _defaults, _cache, ok, _failed):
        ok.append("raw")
        return []

    monkeypatch.setattr(sweep.tcgplayer, "collect", collect)
    for source in (Spent, Browser):
        run_id = sweep.run(db, s, browser=lambda kind=source: kind(lambda _n: None))
        assert db.one("SELECT status FROM runs WHERE id = ?", run_id)["status"] == "failed"


def test_a_want_whose_raw_search_never_worked_goes_first(env):
    s, db = env
    vegito, gogeta = db.wants()
    raw = {k: v for k, v in gogeta.items() if not k.startswith("_")} | {"rawq": "gogeta"}
    db.save_want(raw, gogeta["_id"])
    sweep.run(db, s, browser=lambda: Spent(lambda n: [ROW] if n < 3 else None))
    order = [w["_id"] for w in health.longest_waiting(db, db.watched())]
    assert order == [gogeta["_id"], vegito["_id"]]


def test_old_tallies_go_but_not_the_last_of_a_want(env):
    _s, db = env
    vegito, gogeta = (w["_id"] for w in db.wants())
    tally = {"kind": "psa", "returned": 1, "kept": 1, "reasons": {}}
    for run_id, want_id in ((1, vegito), (2, vegito), (3, gogeta), (90, gogeta)):
        health.record(db, run_id, want_id, [tally])
    health.prune(db, 90)
    kept = db.all("SELECT run_id, want_id FROM want_runs ORDER BY run_id")
    assert [tuple(r) for r in kept] == [(2, vegito), (90, gogeta)]


def test_a_want_edited_during_a_sweep_does_not_make_it_a_failure(env, monkeypatch):
    s, db = env
    monkeypatch.setattr(sweep, "photo_check", lambda *_a: db.run("DELETE FROM want_runs"))
    run_id = sweep_with(db, s, lambda _n: [ROW])
    row = db.one("SELECT * FROM runs WHERE id = ?", run_id)
    assert (row["status"], row["listings"]) == ("success", 1)


def test_the_next_sweep_starts_with_what_the_last_one_did_not_reach(env):
    s, db = env
    ids = [w["_id"] for w in db.wants()]

    def order():
        return [w["_id"] for w in health.longest_waiting(db, db.watched())]

    assert order() == ids
    sweep.run(db, s, browser=lambda: Spent(lambda n: [ROW] if n == 1 else None))
    assert order() == ids[::-1]  # the second search was refused
    asked = []

    class Asks(Browser):
        def search(self, url):
            asked.append(url)
            return super().search(url)

    sweep.run(db, s, browser=lambda: Asks(lambda _n: [ROW]))
    assert "gogeta" in asked[0]
    assert order() == ids


def test_a_run_of_failed_sweeps_sends_one_quiet_alert(env, monkeypatch):
    s, db = env
    told, answer = [], ["sent"]

    def send(*a, **_k):
        if a[1].startswith("Problem"):
            told.append((a[1], a[2], a[5]))
        return answer[0]

    def refused(**k):
        sweep.run(db, s, browser=lambda: Spent(lambda _n: None), **k)

    monkeypatch.setattr(sweep.notify, "send", send)
    refused(notify_on=False)  # neither a sweep told to be quiet nor one of a single want
    refused(want_ids=[w["_id"] for w in db.wants()])
    assert not told
    answer[0] = "failed: a channel refused the message"
    refused()
    answer[0] = "sent"
    refused()  # the alert that did not leave is tried again
    refused()
    words = "Reason: its one source failed. No more alerts about this until a sweep has worked."
    assert told == [("Problem: the sweep failed", words, sweep.notify.QUIET)] * 2
    sweep.run(
        db, s, want_ids=[w["_id"] for w in db.wants()], browser=lambda: Browser(lambda _n: [ROW])
    )
    refused()  # a good sweep of some wants only does not clear it
    assert len(told) == 2
    sweep_with(db, s, lambda _n: [ROW], notify_on=False)  # it worked, told to be quiet or not
    refused()
    assert len(told) == 3
