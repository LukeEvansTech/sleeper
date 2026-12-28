"""The scheduled sweep when another one holds the lock at its time: it waits, for a while, and runs."""

# pylint: disable=redefined-outer-name,missing-function-docstring  # fixtures by name; test names say it
import datetime as dt
import threading
import time

import pytest
from fieldkit import runs
from fieldkit import scheduler as fk_scheduler
from sleeper import health, scheduled, sweep
from sleeper.web import create_app
from test_ledger import ROW, Browser, env  # noqa: F401  pylint: disable=unused-import


@pytest.fixture
def job(env, monkeypatch):  # noqa: F811
    """The app's own scheduled job, as the scheduler's thread calls it."""
    s, db = env
    monkeypatch.setattr(scheduled, "EVERY", 0.05)
    monkeypatch.setattr(sweep, "default_source", lambda _s: Browser(lambda _n: [ROW]))
    monkeypatch.setattr(sweep.printings, "check", lambda *_a, **_k: 0)
    jobs = {}

    def keep(_expr, _tz, call, name="sweep"):
        jobs[name] = call

    monkeypatch.setattr(fk_scheduler, "start", keep)
    monkeypatch.setattr(fk_scheduler, "missed", lambda *_a: False)
    create_app(s, db, start_scheduler=True)
    return jobs["sweep"]


def triggers(db):
    return [(r["trigger"], r["status"]) for r in db.all("SELECT * FROM runs ORDER BY id")]


def test_a_scheduled_sweep_waits_for_the_one_that_holds_the_lock(env, job):  # noqa: F811
    _, db = env
    fired = threading.Thread(target=job)
    with runs.only(db):
        fired.start()
        time.sleep(0.6)
        assert fired.is_alive() and not triggers(db)  # waiting, and nothing recorded yet
    fired.join(60)
    assert not fired.is_alive() and triggers(db) == [("schedule", "success")]


def test_two_scheduled_sweeps_never_run_at_once(env, job, monkeypatch):  # noqa: F811
    _, db = env
    inside, most = [], []

    def answer(_n):
        inside.append(1)
        most.append(len(inside))
        time.sleep(0.2)
        inside.pop()
        return [ROW]

    monkeypatch.setattr(sweep, "default_source", lambda _s: Browser(answer))
    both = [threading.Thread(target=job) for _ in range(2)]
    for t in both:
        t.start()
    for t in both:
        t.join(60)
    assert max(most) == 1 and triggers(db) == [("schedule", "success")] * 2


def test_waiting_too_long_is_told(env, job, monkeypatch, caplog):  # noqa: F811
    _, db = env
    told = []
    monkeypatch.setattr(health.notify, "failed", lambda *a, **k: told.append((a[2], k["noun"])))
    monkeypatch.setattr(scheduled, "LONGEST", 0.3)
    with runs.only(db):
        job()
    assert told == [("Another sweep was still running after 0 minutes", "sweep")]
    assert "still running" in caplog.text
    # no row: it would be newer than the sweep that is running, whose finds the summary would skip
    assert not triggers(db)


@pytest.mark.parametrize(
    "expr,minutes", [("0 2,8,14,20 * * *", 60), ("0 * * * *", 15), ("0,10 9 * * *", 2.5)]
)
def test_the_wait_is_well_under_the_gap_between_sweeps(expr, minutes):
    at = dt.datetime(2026, 12, 28, 9, 0, tzinfo=dt.UTC)
    assert scheduled.patience(expr, "Europe/London", at) == minutes * 60
