"""Pins what each alert hands the shared send, so a later change cannot alter the wording unseen."""

# pylint: disable=redefined-outer-name  # pytest fixtures are injected by name
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from sleeper import config, sweep
from sleeper.db import DB
from sleeper.web import create_app
from test_web import ROW, FakeBrowser

URLS = "pover://user@token"
WANT = {"set": "DBS", "who": "Vegito", "q": "vegito psa 10", "max": {"any": 1150}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    monkeypatch.setenv("SLEEPER_PUBLIC_URL", "https://sleeper.example")
    monkeypatch.setenv("APPRISE_URLS", URLS)
    monkeypatch.setenv("SLEEPER_ALERT_INDIVIDUAL", "1")
    s = config.load()
    db = DB(s.common.db_path)
    sent: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(sweep.notify, "send", lambda *a, **k: sent.append((a, k)) or "sent")
    return s, db, TestClient(create_app(s, db), base_url="https://sleeper.example"), sent


@pytest.mark.parametrize("slots", [1, 2])
def test_a_low_bid_keeps_its_rating_without_taking_a_fixed_price_alert_slot(env, slots):
    s, db, client, sent = env
    client.post("/api/import", json={"wants": [WANT]})
    db.put("baseline_done", True)
    db.run(
        "INSERT INTO sold (item_id, want_id, kind, star, usd, date, title) "
        "VALUES ('900', ?, 'psa', '-', 1000, date('now'), 'Vegito PSA 10')",
        db.wants()[0]["_id"],
    )
    s = replace(s, alert_individual=slots)
    fixed = {**ROW, "id": "222", "price": "$850.00", "text": "Vegito PSA 10 $850.00 Free delivery"}
    sweep.run(db, s, browser=lambda: FakeBrowser([ROW, fixed]))

    first, second = [args for args, _ in sent]
    assert first[1] == "GOOD: Vegito PSA 10 $850"
    if slots == 1:
        assert second[1:3] == ("Card deals: 1 more", "great: Vegito PSA 10 $706")
    else:
        assert second[1] == "GREAT: Vegito PSA 10 $706"
        assert "Expected finish $1,000 before delivery" in second[2]


def test_each_alert_passes_exact_arguments(env):
    s, db, client, sent = env
    client.post("/api/import", json={"wants": [WANT], "pop": {"fetched": "2026-11-04", "rows": []}})
    run1 = sweep.run(db, s, browser=lambda: FakeBrowser([ROW]))
    rows = [ROW, {**ROW, "id": "222", "price": "$650.00"}, {**ROW, "id": "333", "price": "$660.00"}]
    run2 = sweep.run(db, s, browser=lambda: FakeBrowser(rows))
    client.post("/ops/test-alert")
    assert sent == [
        (
            (
                URLS,
                "sleeper is watching: 1 deals live now",
                "From now on each new deal gets its own alert.",
                f"https://sleeper.example/run/{run1}",
                "Open deals",
            ),
            {"db": db, "common": s.common, "open": "deals"},
        ),
        (
            (
                URLS,
                "GOOD: Vegito PSA 10 $656",
                "Auction: no sold median to judge the finish by; bid up to $1,144.36. · auction 3 bids 35m left",
                "https://sleeper.example/deal/222/psa",
                "Open deal",
            ),
            {"db": db, "common": s.common, "open": "deals/222/psa", "collapse": "222/psa"},
        ),
        (
            (
                URLS,
                "Card deals: 1 more",
                "good: Vegito PSA 10 $666",
                f"https://sleeper.example/run/{run2}",
                "Open all deals",
            ),
            {"db": db, "common": s.common, "open": "deals"},
        ),
        (
            (
                URLS,
                "sleeper test alert",
                "Tap to open the deal list.",
                "https://sleeper.example/",
                "Open sleeper",
            ),
            {"db": db, "common": s.common, "open": "deals"},
        ),
    ]
