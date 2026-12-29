"""/metrics and /health expose the app and shared metrics."""

import datetime as dt

import pytest
from fastapi.testclient import TestClient
from fieldkit import clients, runs
from sleeper import config
from sleeper.db import DB
from sleeper.web import create_app


@pytest.fixture
def env(tmp_path, monkeypatch):  # pylint: disable=missing-function-docstring
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    monkeypatch.setenv("SLEEPER_PUBLIC_URL", "https://sleeper.example")
    s = config.load()
    db = DB(s.common.db_path)
    return s, db, TestClient(create_app(s, db), base_url="https://sleeper.example")


# The app's own part of /metrics, byte for byte; the shared fieldkit_* series follow it.
OLD_METRICS = (
    "# HELP sleeper_last_success_timestamp_seconds End of the last full sweep that searched "
    "and alerted without a failure.\n# TYPE sleeper_last_success_timestamp_seconds gauge\n"
    "sleeper_last_success_timestamp_seconds {last}\n"
    "# TYPE sleeper_run_in_progress gauge\n"
    "sleeper_run_in_progress {running}\n"
    "# TYPE sleeper_live_deals gauge\n"
    "sleeper_live_deals {live}\n"
    "# TYPE sleeper_wants gauge\n"
    "sleeper_wants {wants}\n"
    "# TYPE sleeper_photos_bytes gauge\n"
    "sleeper_photos_bytes 0\n"
)


def _own(text: str) -> str:
    """The app's own series: everything before the first shared one."""
    return text[: text.index("# HELP fieldkit_")]


def test_metrics_and_health_text_is_unchanged(env):  # pylint: disable=redefined-outer-name
    """The app keeps its own series and checks search and delivery outcomes."""
    s, db, client = env
    assert client.get("/health").json() == {"ok": True, "version": s.common.version}
    empty = client.get("/metrics")
    assert empty.headers["content-type"].startswith("text/plain")
    assert _own(empty.text) == OLD_METRICS.format(last=0, running=0, live=0, wants=0)
    for name in ("build_info", "last_success_timestamp_seconds", "schedule_interval_seconds"):
        assert f"\nfieldkit_{name}" in empty.text

    client.post(
        "/api/import",
        json={"wants": [{"set": "EVA", "who": "Rei", "q": "rei", "max": {"any": 300}}]},
    )
    wid = db.wants()[0]["_id"]
    with db.tx() as c:
        c.execute(
            "INSERT INTO listings (item_id, kind, want_id, title, usd, star, deal, first_seen, "
            "last_seen) VALUES ('a1', 'psa', ?, 'Rei', 100, '-', 1, '2026-11-08T12:00:00', "
            "'2026-11-08T12:00:00')",
            (wid,),
        )
        # Only the last row counts: it searched and alerted cleanly. The newer ones do not.
        for status, searches, alerts, finished in (
            ("success", 3, "2 sent", "2026-11-08 10:00:00"),
            ("success", 3, "", "2026-11-08 11:00:00"),
            ("success", 0, "", "2026-11-08 12:00:00"),
            ("success", 3, "failed", "2026-11-08 13:00:00"),
            ("success", 3, "1 sent, failed: x", "2026-11-08 14:00:00"),
            ("failed", 3, "", "2026-11-08 15:00:00"),
        ):
            c.execute(
                "INSERT INTO runs (status, searches, alerts, finished) VALUES (?, ?, ?, ?)",
                (status, searches, alerts, finished),
            )
    last = int(dt.datetime(2026, 11, 8, 11, tzinfo=dt.timezone.utc).timestamp())
    want = OLD_METRICS.format(last=last, running=0, live=1, wants=1)
    assert _own(client.get("/metrics").text) == want
    with runs.only(db) as mine:  # a sweep holds this lock while it runs
        assert mine
        assert _own(client.get("/metrics").text) == OLD_METRICS.format(
            last=last, running=1, live=1, wants=1
        )


def test_phone_versions_show_on_metrics(env):  # pylint: disable=redefined-outer-name
    """A phone call to /api/v1 adds both phone series with its labels; a browser adds none."""
    _s, _db, client = env
    clients.reset()
    try:
        client.get("/api/v1/wants", headers={"User-Agent": "Mozilla/5.0 (iPhone)"})
        assert "phone" not in client.get("/metrics").text
        client.get("/api/v1/wants", headers={"User-Agent": "Sleeper/0.2.3 (10; iOS 26.1)"})
        text = client.get("/metrics").text
        labels = '{version="0.2.3",build="10",os="26.1"}'
        assert f"sleeper_phone_requests_total{labels} 1\n" in text
        assert f"sleeper_phone_last_seen_timestamp_seconds{labels} " in text
    finally:
        clients.reset()


@pytest.mark.parametrize("part", ["new slab", "one card", "some cards"])
def test_part_success_cannot_hide_a_failed_full_sweep(env, part):
    _, db, client = env

    def record(hour, trigger, status):
        db.run(
            "INSERT INTO runs (started, finished, status, trigger, searches) "
            "VALUES (?, ?, ?, ?, 1)",
            f"2026-11-08 {hour}:00:00",
            f"2026-11-08 {hour}:01:00",
            status,
            trigger,
        )

    def check(hour):
        stamp = dt.datetime(2026, 11, 8, hour, 1, tzinfo=dt.timezone.utc)
        assert (
            f"sleeper_last_success_timestamp_seconds {int(stamp.timestamp())}\n"
            in client.get("/metrics").text
        )
        status = client.get("/api/v1/status").json()
        assert status["last_success_at"] == stamp.strftime("%Y-%m-%dT%H:%M:%SZ")
        assert status["last_run"]["status"] == "success"

    record(10, "schedule", "success")
    record(11, "schedule", "failed")
    record(12, "manual", "partial")
    record(13, part, "success")
    check(10)
    record(14, "manual", "success")
    check(14)
