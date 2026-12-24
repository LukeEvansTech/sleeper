"""The phone's price trend, franchise headings and Owned button: the figures and words the pages
draw, from the same functions. Every card name here is made up."""

# pylint: disable=redefined-outer-name  # pytest fixtures are injected by name

import datetime as dt
import functools
import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from markupsafe import escape
from sleeper import cards, config, owned, trend, web
from sleeper.db import DB
from sleeper.web import create_app

FIXTURES = Path(__file__).parent / "fixtures" / "phone"
NOW = dt.date(2026, 12, 5)
NEXT = "2026-12-05T12:00:00Z"  # stands for the next run in status.json, so the phone can decode it
SEEN = "2026-12-05 10:00:00"  # a sweep time the deal page can read  # the trend sentence counts days back from here
WANTS = [
    {"set": "FIN", "who": "Quillfern Lantern Moth", "q": "quillfern lantern moth"},
    {"set": "ZZX", "who": "Brassle the Tin Heron", "q": "brassle tin heron"},
]
SALES = [  # want 1: five PSA 10 sales, two raw; want 2 none
    ("a", 1, "psa", "-", 410, "2026-10-14", "Quillfern Lantern Moth PSA 10"),
    ("b", 1, "psa", "-", 395, "2026-10-29", "Quillfern Lantern Moth PSA 10 FIN"),
    ("c", 1, "psa", "-", 360, "2026-11-12", "PSA 10 Quillfern Moth"),
    ("d", 1, "psa", "-", 340, "2026-11-24", "Quillfern Lantern Moth gem mint"),
    ("e", 1, "psa", "-", 322, "2026-12-04", "Quillfern Lantern Moth PSA 10"),
    ("f", 1, "raw", "-", 41, "2026-11-30", "Quillfern Lantern Moth NM"),
]


@pytest.fixture
def env(tmp_path, monkeypatch):
    for name in [n for n in os.environ if n.startswith("SLEEPER_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    monkeypatch.setenv("SLEEPER_PUBLIC_URL", "https://sleeper.example")
    fixed = functools.partial(trend.panels, now=NOW)
    monkeypatch.setattr(trend, "panels", fixed)  # the API's call
    monkeypatch.setattr(web, "panels", fixed)  # the page's
    s = config.load()
    db = DB(s.common.db_path)
    client = TestClient(create_app(s, db), base_url="https://sleeper.example")
    client.post("/api/import", json={"wants": WANTS})
    with db.tx() as c:
        c.executemany(
            "INSERT INTO sold (item_id, want_id, kind, star, usd, date, title) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            SALES,
        )
        c.execute(
            "INSERT INTO listings (item_id, kind, want_id, title, usd, star, first_seen, "
            "last_seen, active) VALUES ('l1', 'psa', 1, 'Quillfern PSA 10', 375, '-', 'x', 'x', 1)"
        )
    return db, client


def fixture(name: str):
    return json.loads((FIXTURES / name).read_text())


def test_trend_matches_fixture_and_the_page_words(env):
    _, client = env
    got = client.get("/api/v1/wants/1/trend").json()
    assert got == fixture("trend.json")
    page = client.get("/?want=1&show=all").text
    for p in got["panels"]:
        assert str(escape(p["title"])) in page and str(escape(p["sentence"])) in page
        for r in p["refs"]:
            assert r["label"] in page
        for pt in p["points"]:
            # The chart shows the price first and puts the sale title on its own line.
            date, price, title = map(escape, pt["label"].split(" · ", 2))
            assert f'<b class="num">{price}</b> {date}<span>{title}</span>' in page
    assert got["panels"][1]["empty_text"] in page  # the raw panel with one sale draws nothing


def test_a_want_with_no_sales_has_one_empty_panel_and_unknown_is_404(env):
    _, client = env
    got = client.get("/api/v1/wants/2/trend").json()
    assert got["panels"] == [
        {
            "title": "Price trend",
            "sentence": "",
            "tone": "plain",
            "empty_text": "Not enough sales yet to show a trend.",
            "points": [],
            "line": None,
            "ticks": [],
            "refs": [],
        }
    ]
    assert "Not enough sales yet to show a trend." in client.get("/?want=2&show=all").text
    r = client.get("/api/v1/wants/999/trend")
    assert r.status_code == 404 and set(r.json()) == {"error"}


def test_wants_carry_franchise_and_own_and_match_fixture(env):
    db, client = env
    db.mark_owned(2, "PSA 9")
    got = client.get("/api/v1/wants").json()
    assert got == fixture("wants.json")
    moth = got["sets"][0]["wants"][0]
    assert moth["own"] == owned.OWN and moth["franchise"] == "Final Fantasy"
    assert [x["name"] for x in got["sets"]] == ["FIN"]  # the owned heron is on Owned, not here
    assert got["franchises"] == ["Final Fantasy"]


def test_listings_carry_franchise_and_the_list_order(env):
    db, client = env
    with db.tx() as c:
        c.execute(
            "INSERT INTO listings (item_id, kind, want_id, title, usd, star, first_seen, "
            "last_seen, active, deal) VALUES ('l2', 'psa', 2, 'Heron', 90, '-', 'x', 'x', 1, 1)"
        )
    for path in ("/api/v1/deals?show=all", "/api/v1/ended"):
        got = client.get(path).json()
        assert got["view_labels"] == cards.VIEW_LABELS
        assert got["franchises"] == cards.order(got["deals"])
        assert all(d["franchise"] for d in got["deals"])
    deals = client.get("/api/v1/deals?show=all").json()["deals"]
    assert {d["want"]["id"]: d["franchise"] for d in deals} == {1: "Final Fantasy", 2: "Other"}
    page = client.get("/?show=all").text
    assert f">{cards.VIEW_LABELS['list']}<" in page and f">{cards.VIEW_LABELS['cards']}<" in page


def test_owned_marks_like_the_page_and_refuses_what_it_does_not_offer(env):
    db, client = env
    r = client.post("/api/v1/wants/1/owned", json={"grade": "PSA 10"})
    assert r.status_code == 200 and r.json() == fixture("owned.json")
    assert db.owned()[1]["grade"] == "PSA 10" and not db.want(1)["_enabled"]
    again = client.post("/api/v1/wants/1/owned", json={"grade": "PSA 9"})
    assert again.status_code == 409 and set(again.json()) == {"error"}
    assert db.owned()[1]["grade"] == "PSA 10"
    for bad in ({"grade": 10}, ["PSA 10"], "PSA 10"):
        r = client.post("/api/v1/wants/2/owned", json=bad)
        assert r.status_code == 400 and set(r.json()) == {"error"}
    assert 2 not in db.owned()
    blank = client.post("/api/v1/wants/2/owned", json={"grade": "  "}).json()
    assert blank["owned"] == owned.OWN["grade"] == db.owned()[2]["grade"]
    assert client.post("/api/v1/wants/999/owned", json={}).status_code == 404


def test_a_long_grade_is_cut_as_the_page_cuts_it(env):
    db, client = env
    long = "BGS 9.5 black label pristine"
    client.post("/api/v1/wants/1/owned", json={"grade": long})
    client.post("/wants/2/owned", data={"grade": long})
    assert db.owned()[1]["grade"] == db.owned()[2]["grade"] == long[: owned.GRADE_MAX]


def test_the_page_draws_the_owned_button_from_the_shared_words(env):
    _, client = env
    page = client.get("/wants/1").text
    form = page[page.index('action="/wants/1/owned"') : page.index("</form>")]
    own = owned.OWN
    assert f'aria-label="{own["title"]}"' in form and f">{own['submit_label']}</button>" in form
    assert f'value="{own["grade"]}"' in form and own["grade_label"] in form
    assert all(f'<option value="{g}">' in form for g in own["grades"])


def test_a_deal_carries_the_owned_button_of_its_want(env):
    db, client = env
    with db.tx() as c:
        c.execute(
            "INSERT INTO listings (item_id, kind, want_id, title, usd, star, first_seen, "
            "last_seen, active, deal) VALUES ('l2', 'psa', 2, 'Heron', 90, '-', ?, ?, 1, 1)",
            (SEEN, SEEN),
        )
        c.execute("UPDATE listings SET first_seen = ?, last_seen = ?", (SEEN, SEEN))
    db.mark_owned(2, "PSA 9")
    deals = client.get("/api/v1/deals?show=all").json()["deals"]
    # the listing of the owned want left the live list; its page offers no Owned button
    assert {d["want"]["id"]: d["want"]["own"] for d in deals} == {1: owned.OWN}
    assert client.get("/api/v1/deals/l2/psa").json()["want"]["own"] is None
    one = client.get("/api/v1/deals/l1/psa").json()
    assert one["want"]["own"] == owned.OWN
    assert {o["want"]["id"]: o["want"]["own"] for o in one["others"]} in ({}, {1: owned.OWN})


def test_the_page_shares_the_figures_and_blank_grade_words(env):
    _, client = env
    got = client.get("/api/v1/wants/1/trend").json()
    assert got["figures_label"] == trend.FIGURES
    assert trend.FIGURES in client.get("/?want=1&show=all").text
    assert owned.OWN["grade_placeholder"] == f"{owned.DEFAULT_GRADE} if left blank"
    assert f'placeholder="{owned.OWN["grade_placeholder"]}"' in client.get("/wants/1").text


def _run_rows(db):
    """Two finished sweeps at fixed times: one that delivered, then a crash."""
    with db.tx() as c:
        c.execute(
            "INSERT INTO runs (started, finished, status, trigger, listings, alerts, searches) "
            "VALUES ('2026-12-05 08:00:00', '2026-12-05 08:04:00', 'success', "
            "'schedule', 12, 'sent', 3)"
        )
        c.execute(
            "INSERT INTO runs (started, finished, status, trigger, error) VALUES "
            "('2026-12-05 10:00:00', '2026-12-05 10:00:30', 'failed', 'manual', "
            "'RuntimeError: disk on fire')"
        )


def _steady(status: dict) -> dict:
    """Status without what changes by the clock or the build: the next run and the version."""
    lines = [
        {**x, "at": NEXT if x["at"] == status["next_run_at"] else x["at"]}
        for x in status["lines"]
        if x["label"] != "Version"
    ]
    return {**status, "version": "0.28.1", "next_run_at": NEXT, "lines": lines}


def test_the_phone_reads_status_and_runs(env):
    db, client = env
    _run_rows(db)
    status = client.get("/api/v1/status").json()
    assert status["next_run_at"] and status["name"] == "sleeper"
    # the crash is the last run, the earlier sweep the last success: the gauge's own condition
    assert status["last_run"]["status"] == "failed"
    assert status["last_success_at"] == "2026-12-05T08:04:00Z"
    assert _steady(status) == fixture("status.json")
    assert client.get("/api/v1/runs").json() == fixture("runs.json")
