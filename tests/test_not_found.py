"""A browser's missing-item page offers the page the item belongs to; the API keeps JSON."""

import pytest
from fastapi.testclient import TestClient
from sleeper import config
from sleeper.db import DB
from sleeper.web import create_app


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    monkeypatch.setenv("SLEEPER_PUBLIC_URL", "https://sleeper.example")
    s = config.load()
    db = DB(s.common.db_path)
    return s, db, TestClient(create_app(s, db), base_url="https://sleeper.example")


@pytest.mark.parametrize(
    ("path", "said", "label", "to"),
    [
        ("/run/999999", "Run not found.", "Open Runs", "/runs"),
        ("/wants/999999", "Want not found.", "Open Wanted", "/wants"),
        ("/?want=999999", "Want not found.", "Open Wanted", "/wants"),
        ("/deal/999/psa", "Listing not found.", "Open Deals", "/"),
        ("/summary/last", "No summary has been sent yet.", "Open Summary", "/summary"),
        (
            "/export/download?code=NOPE",
            "No cards match those print sets and treatments.",
            "Open Export",
            "/export",
        ),
    ],
)
def test_a_missing_item_page_has_its_own_way_back(env, path, said, label, to):
    _, _, c = env
    page = c.get(path, headers={"accept": "text/html"})
    assert page.status_code == 404 and said in page.text
    assert f'href="{to}"' in page.text and label in page.text


def test_a_missing_item_under_the_api_keeps_its_json(env):
    _, _, c = env
    for path in ("/api/v1/deals/999/psa", "/api/v1/deals?want=999999"):
        got = c.get(path, headers={"accept": "text/html"})
        assert got.status_code == 404 and got.headers["content-type"].startswith("application/json")
