"""The Deals page's empty state: its way-out links keep the filters they do not relax."""

import html

from fastapi.testclient import TestClient
from fieldkit import runs
from sleeper import config, sweep
from sleeper.db import DB
from sleeper.web import create_app


def test_the_empty_state_links_keep_the_other_filters(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    s = config.load()
    client = TestClient(create_app(s, DB(s.common.db_path)), base_url="http://localhost")
    page = html.unescape(client.get("/?show=deals&set=BT1&max=100").text)
    assert "Nothing matches these filters" in page
    assert 'href="/?show=deals">Clear listing filters' in page
    page = html.unescape(client.get("/?show=new&set=BT1&kind=psa").text)
    assert 'href="/?show=new">Clear listing filters' in page
    for query in ("set=BT1", "max=1", "kind=raw&max=1&set=BT1"):
        page = html.unescape(client.get("/?show=all&view=cards&" + query).text)
        assert 'href="/?show=all&view=cards">Clear listing filters' in page
        assert "No live listings yet" not in page
    page = client.get("/?show=all&max=invalid&held=invalid").text
    assert "No live listings yet" in page


def test_only_the_runs_panels_refresh_during_a_sweep(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    s = config.load()
    db = DB(s.common.db_path)
    client = TestClient(create_app(s, db), base_url="http://localhost")
    assert "data-runs-refresh" not in client.get("/runs").text
    with runs.only(db):
        page = client.get("/runs").text
        assert 'http-equiv="refresh"' not in page
        assert 'data-runs-refresh="/runs"' in page
        controls, diagnostics = page.split('data-runs-panel="diagnostics"')
        assert 'action="/ops/test-alert"' in controls
        assert "<form" not in diagnostics and 'data-runs-panel="after"' in diagnostics


def test_later_listing_pages_keep_filters_and_only_matches_are_scored(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    s = config.load()
    db = DB(s.common.db_path)
    client = TestClient(create_app(s, db), base_url="http://localhost")
    want = db.save_want({"set": "DBS", "who": "Ember", "q": "Ember", "max": {"any": 120}})
    with db.tx() as conn:
        conn.executemany(
            """INSERT INTO listings(item_id,kind,want_id,title,usd,ship,star,deal,first_seen,last_seen,cap)
               VALUES (?, 'psa', ?, 'PSA 10 Ember', ?, 5, '', 1, '2026-01-01', '2026-01-01', 120)""",
            [(str(1000 + i), want, i + 1) for i in range(401)],
        )
    query = "show=all&sort=price&set=DBS"
    first = client.get("/api/v1/deals?" + query).json()
    assert first["total"] == 401 and len(first["deals"]) == first["next_offset"] == 400
    second = client.get("/api/v1/deals?" + query + "&offset=400").json()
    assert "next_offset" not in second and second["deals"][0]["item_id"] == "1400"
    assert second["counts"] == first["counts"]
    page = html.unescape(client.get("/?" + query).text)
    assert f'href="/?{query}&page=2"' in page and "/deal/1400/psa" not in page
    assert "/deal/1400/psa" in client.get("/?" + query + "&page=2").text
    assert client.get("/api/v1/deals?" + query + "&max=6").json()["total"] == 1

    def unexpected(*_args):
        raise AssertionError("a filtered-out listing was scored")

    monkeypatch.setattr(sweep, "verdict_for", unexpected)
    for part in ("kind=raw", "buy=auction", "max=5", "set=Other", "q=unmatched"):
        result = client.get("/api/v1/deals?show=all&" + part).json()
        assert result["total"] == 0
        if part == "kind=raw":
            assert result["counts"]["kind"]["psa"] == 401
