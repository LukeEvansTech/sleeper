"""The Deals page's empty state: its way-out links keep the filters they do not relax."""

import html

from fastapi.testclient import TestClient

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
