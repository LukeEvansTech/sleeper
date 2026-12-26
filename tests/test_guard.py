"""Who may reach the pages: known host names only, and a write only from our own pages or a
client that sends no browser headers (the phone, curl). Every name here is made up."""

import logging
import os

import pytest
from fastapi.testclient import TestClient
from sleeper import __main__ as cli
from sleeper import config, export
from sleeper.db import DB
from sleeper.web import create_app

HOST = "sleeper.example.test"
OURS = f"https://{HOST}"
CROSS = [
    {"origin": "https://elsewhere.example"},
    {"sec-fetch-site": "cross-site"},
    {"origin": "null"},
]
WANT = {"set": "DBS", "who": "Vegito BT7-118", "q": "vegito bt7-118 psa 10"}
# One of each kind of write: a page form, a JSON import, an upload, the phone's JSON.
WRITES = [
    ("POST", "/wants/{want}/owned", {"data": {"grade": "PSA 9"}}),
    ("POST", "/api/import", {"json": {"wants": [{"set": "FMA", "who": "Scar", "q": "s"}]}}),
    ("PUT", "/api/refs/new.jpg", {"content": b"x" * 2000}),
    ("POST", "/api/v1/deals/111/psa/block", {"json": {"reason": "no"}}),
]


def build(tmp_path, monkeypatch, **env):
    """The app with only the given settings: nothing inherited from the shell running the tests."""
    for name in list(os.environ):
        if name.startswith("SLEEPER_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    s = config.load()
    db = DB(s.common.db_path)
    want = db.save_want(WANT)
    db.run(
        "INSERT INTO listings (item_id, want_id, kind, title, usd, star, first_seen, last_seen)"
        " VALUES ('111', ?, 'psa', 'PSA 10 Vegito', 700, '', ?, ?)",
        want,
        "2026-01-01T00:00:00",
        "2026-01-01T00:00:00",
    )
    return create_app(s, db), db, s, want


@pytest.fixture
def guarded(tmp_path, monkeypatch):
    return build(
        tmp_path, monkeypatch, SLEEPER_PUBLIC_URL=OURS, SLEEPER_ALLOWED_HOSTS="sleeper.internal"
    )


def state(db, s):
    return (
        [w["who"] for w in db.wants()],
        db.owned(),
        db.blocked(),
        sorted(p.name for p in s.refs_dir.iterdir()),
    )


def test_an_unknown_host_is_refused_once_hosts_are_configured(guarded):
    app = guarded[0]
    assert TestClient(app, base_url="http://elsewhere.example").get("/").status_code == 400
    assert TestClient(app, base_url=OURS).get("/").status_code == 200
    assert TestClient(app, base_url="http://sleeper.internal:8080").get("/").status_code == 200
    assert TestClient(app, base_url="http://localhost:8080").get("/").status_code == 200


def test_probes_and_the_scrape_answer_under_any_host(guarded):
    client = TestClient(guarded[0], base_url="http://10.0.0.9:8080")
    assert client.get("/health").status_code == 200
    assert client.get("/metrics").status_code == 200
    assert client.get("/wants").status_code == 400
    assert client.get("/api/v1/wants").status_code == 400


def test_with_no_hosts_configured_only_local_names_are_answered_and_a_warning_says_so(
    tmp_path, monkeypatch, caplog
):
    with caplog.at_level(logging.WARNING):
        app = build(tmp_path, monkeypatch)[0]
    assert "SLEEPER_ALLOWED_HOSTS" in caplog.text
    for local in ("http://localhost:8080", "http://127.0.0.1:8080"):
        assert TestClient(app, base_url=local).get("/").status_code == 200
    other = TestClient(app, base_url="http://anything.example")
    assert other.get("/").status_code == 400
    assert other.get("/health").status_code == 200
    assert other.get("/metrics").status_code == 200


@pytest.fixture(name="serve")
def fixture_serve(tmp_path, monkeypatch):
    """Runs ``serve`` with the server itself faked, and gives the address it would listen on."""
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    monkeypatch.setattr(cli.logs, "setup", lambda: None)  # it would replace caplog's handler
    monkeypatch.setattr("sleeper.web.create_app", lambda *a, **k: None)
    listened = []
    monkeypatch.setattr("uvicorn.run", lambda _app, **kw: listened.append(kw["host"]))

    def run(**env):
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        assert cli.main(["serve"]) == 0
        return listened.pop()

    return run


def test_serve_listens_on_loopback_unless_the_address_is_set(serve, caplog):
    assert serve() == "127.0.0.1"
    assert serve(SLEEPER_HOST="") == "127.0.0.1"  # empty counts as not set
    assert "Listening on" not in caplog.text
    assert serve(SLEEPER_HOST="192.0.2.10") == "192.0.2.10"


def test_serve_beyond_loopback_without_a_public_url_says_who_signs_people_in(serve, caplog):
    serve(SLEEPER_HOST="192.0.2.10")
    assert "Listening on 192.0.2.10 with no SLEEPER_PUBLIC_URL" in caplog.text
    caplog.clear()
    serve(SLEEPER_PUBLIC_URL=OURS)
    assert "Listening on" not in caplog.text


@pytest.mark.parametrize("headers", CROSS)
@pytest.mark.parametrize("method,path,kw", WRITES)
def test_a_write_another_site_sent_is_refused_and_changes_nothing(
    guarded, method, path, kw, headers
):  # pylint: disable=too-many-arguments,too-many-positional-arguments
    app, db, s, want = guarded
    before = state(db, s)
    client = TestClient(app, base_url=OURS)
    got = client.request(
        method, path.format(want=want), headers=headers, follow_redirects=False, **kw
    )
    assert got.status_code == 403
    assert state(db, s) == before


def test_a_write_from_our_own_page_is_accepted(guarded):
    app, db, _, want = guarded
    client = TestClient(app, base_url=OURS)
    ours = {"origin": OURS, "sec-fetch-site": "same-origin"}
    r = client.post(
        f"/wants/{want}/owned", data={"grade": "PSA 9"}, headers=ours, follow_redirects=False
    )
    assert r.status_code == 303 and db.owned()[want]["grade"] == "PSA 9"


def test_a_write_with_no_browser_headers_is_accepted(guarded):
    """The phone app and curl send no Origin and no Sec-Fetch headers."""
    app, db, s, _ = guarded
    client = TestClient(app, base_url=OURS)
    assert client.post("/api/v1/deals/111/psa/block", json={"reason": "no"}).status_code == 200
    assert "111" in db.blocked()
    assert client.put("/api/refs/new.jpg", content=b"x" * 2000).status_code == 200
    assert (s.refs_dir / "new.jpg").exists()


def test_a_download_another_site_sent_does_not_change_the_remembered_choice(guarded):
    app, db, _, _ = guarded
    client = TestClient(app, base_url=OURS)
    sent = {"sec-fetch-site": "cross-site", "sec-fetch-mode": "no-cors", "sec-fetch-dest": "image"}
    assert client.get("/export/download?format=html", headers=sent).status_code == 200
    assert not db.get(export.EXPORT_LAST, {})
    clicked = {
        "sec-fetch-site": "cross-site",
        "sec-fetch-mode": "navigate",
        "sec-fetch-dest": "document",
        "sec-fetch-user": "?1",
    }
    assert client.get("/export/download?format=html", headers=clicked).status_code == 200
    assert db.get(export.EXPORT_LAST, {})["format"] == "html"
