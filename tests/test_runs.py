"""The shared Runs page and Run now: every start goes through the sweep lock."""

import html

import pytest
from fastapi.testclient import TestClient
from fieldkit import runs
from sleeper import config, health, sweep
from sleeper.db import DB
from sleeper.web import create_app

EVIL = {"Origin": "https://evil.example"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    monkeypatch.setenv("SLEEPER_PUBLIC_URL", "https://sleeper.example")
    s = config.load()
    db = DB(s.common.db_path)
    return db, TestClient(create_app(s, db), base_url="https://sleeper.example")


def test_runs_page_has_the_apps_columns_and_panels(env):
    db, client = env
    db.run(
        "INSERT INTO runs (started, finished, status, trigger, searches, listings, deals,"
        " new_deals, alerts) VALUES ('2026-01-02 07:00:00', '2026-01-02 07:01:00', 'success',"
        " 'schedule', 42, 1234, 5, 3, 'sent')"
    )
    page = html.unescape(client.get("/runs").text)
    assert "<th>Searches</th><th>Deals</th><th>Alerted</th>" in page
    assert '<td data-label="Searches">42</td>' in page
    assert '<td data-label="Deals">5</td>' in page
    assert '<td data-label="Alerted">3 sent</td>' in page
    assert '<td data-label="Read" class="num">1,234</td>' in page
    assert "Send a test alert" in page and "Set gem rates" in page
    assert 'action="/runs/now"' in page and "Next run" in page
    assert "Next sweep" not in page
    run_id = db.one("SELECT id FROM runs")["id"]
    assert f'<td><a href="/run/{run_id}"><time' in page
    assert client.get(f"/run/{run_id}").status_code == 200


def test_the_old_path_redirects_with_its_query(env):
    _, client = env
    r = client.get("/ops?page=2", follow_redirects=False)
    assert r.status_code == 301 and r.headers["location"] == "/runs?page=2"
    assert client.get("/ops", follow_redirects=False).headers["location"] == "/runs"
    assert client.post("/ops/run", follow_redirects=False).status_code in (404, 405)


def test_run_now_starts_a_sweep(env, monkeypatch):
    _, client = env
    called = []
    monkeypatch.setattr(sweep, "run", lambda *a, **k: called.append(k["trigger"]) or 1)
    r = client.post("/runs/now", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/runs?run=started"
    assert called == ["manual"]
    assert "Run started." in client.get(r.headers["location"]).text


def test_run_now_while_a_sweep_holds_the_lock_starts_nothing(env):
    db, client = env
    with runs.only(db):
        r = client.post("/runs/now", follow_redirects=False)
    assert r.headers["location"] == "/runs?run=busy"
    assert db.one("SELECT count(*) AS n FROM runs")["n"] == 0
    assert "A run is already going." in client.get("/runs?run=busy").text


def test_a_sweep_that_crashes_reads_failed(env, monkeypatch):
    _, client = env

    def boom(*_a, **_k):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(sweep, "run", boom)
    r = client.post("/runs/now", follow_redirects=False)
    assert r.headers["location"] == "/runs?run=failed"


def test_a_cross_site_press_starts_nothing(env, monkeypatch):
    _, client = env
    called = []
    monkeypatch.setattr(sweep, "run", lambda *a, **k: called.append(1) or 1)
    assert client.post("/runs/now", headers=EVIL, follow_redirects=False).status_code == 403
    assert not called


def test_a_wants_own_sweep_goes_through_the_lock(env, monkeypatch):
    db, client = env
    client.post(
        "/api/import",
        json={
            "wants": [{"set": "DBS", "who": "Vegito", "q": "vegito psa 10", "max": {"any": 900}}]
        },
    )
    want_id = db.one("SELECT id FROM wants")["id"]
    with runs.only(db):
        r = client.post(f"/wants/{want_id}/sweep", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/runs"
    assert db.one("SELECT count(*) AS n FROM runs")["n"] == 0  # refused: the lock was held
    called = []
    monkeypatch.setattr(sweep, "run", lambda *a, **k: called.append(k["want_ids"]) or 1)
    client.post(f"/wants/{want_id}/sweep", follow_redirects=False)
    assert called == [[want_id]]


def test_each_marketplace_says_whether_it_works(env):
    db, client = env
    run_id = runs.start(db)
    runs.source(db, run_id, "eBay", error="every search failed")
    runs.source(db, run_id, "TCGplayer", 12)
    runs.finish(db, run_id, sources=health.SOURCES)
    assert "See each source" in client.get("/runs").text
    assert "TCGplayer" in client.get("/runs/sources").text
    found = {i["name"]: i["state"] for i in client.get("/api/v1/source-health").json()["items"]}
    assert found == {"eBay": "check", "TCGplayer": "ok"}
    assert 'fieldkit_source_state{source="TCGplayer",state="ok"} 1' in client.get("/metrics").text
