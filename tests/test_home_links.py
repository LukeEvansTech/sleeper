"""The Deals page's empty state: its way-out links keep the filters they do not relax."""

import html

from fastapi.testclient import TestClient
from fieldkit import runs
from sleeper import config
from sleeper.db import DB
from sleeper.web import create_app


def test_the_empty_state_links_keep_the_other_filters(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    s = config.load()
    client = TestClient(create_app(s, DB(s.common.db_path)), base_url="http://localhost")
    page = html.unescape(client.get("/?show=deals&set=BT1&max=100").text)
    assert "No deals right now" in page
    assert 'href="/?show=all&set=BT1&max=100"' in page
    page = html.unescape(client.get("/?show=new&set=BT1&kind=psa").text)
    assert 'href="/?show=new&set=BT1"' in page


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
