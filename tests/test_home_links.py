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
    client = TestClient(create_app(s, DB(s.common.db_path)))
    page = html.unescape(client.get("/?show=deals&set=BT1&max=100").text)
    assert "No deals right now" in page
    assert 'href="?show=all&max=100&set=BT1"' in page
    page = html.unescape(client.get("/?show=new&set=BT1&kind=psa").text)
    assert 'href="?show=new&sort=new&set=BT1"' in page or 'href="?show=new&set=BT1"' in page


def test_the_runs_page_reloads_itself_only_while_a_sweep_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    s = config.load()
    db = DB(s.common.db_path)
    client = TestClient(create_app(s, db))
    assert 'http-equiv="refresh"' not in client.get("/ops").text
    with runs.only(db):
        assert 'http-equiv="refresh"' in client.get("/ops").text
