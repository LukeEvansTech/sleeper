"""The figures at the top of Reports and on the phone: each section's own numbers from a seeded
database, its empty words from an empty one, and the page and the phone given the same sections.
Every card name here is made up."""

# pylint: disable=redefined-outer-name  # pytest fixtures are injected by name

import datetime as dt
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sleeper import checklists, config, figures, market
from sleeper import report_sources as sources
from sleeper.db import DB
from sleeper.web import create_app

FIXTURE = Path(__file__).parent / "fixtures" / "phone" / "reports.json"
NOW = dt.date(2026, 12, 18)
WANTS = [  # 1 to 5 are the whole of one sub-set, 6 is one card of another, 7 to 9 are in neither
    *({"set": "FIN", "who": f"Quillfern Town FIN #{n}", "q": "quillfern"} for n in range(310, 315)),
    {"set": "FIN", "who": "Brassle Summon FIC #194", "q": "brassle"},
    {"set": "PKM", "who": "Tin Heron 12/99", "q": "tin heron"},
    {"set": "PKM", "who": "Lantern Moth 13/99", "q": "lantern moth"},
    {"set": "PKM", "who": "Marsh Wren 14/99", "q": "marsh wren"},
]
HELD = [(1, "graded", "PSA 10"), (2, "graded", "PSA 10"), (3, "graded", "10")]  # as typed
HELD += [(4, "graded", "PSA 9"), (5, "in grading", "")]
OWNED = [  # want, grade, guide price for a copy, paid in minor units, currency
    (6, "Raw", 50, 2000, "USD"),
    (7, "Raw x2", 10, 2050, "USD"),
    (8, "Raw", 40, 1000, "GBP"),
    (9, "PSA 9", None, None, None),
]


def day(age: int) -> str:
    return (NOW - dt.timedelta(days=age)).isoformat()


def seed(db: DB) -> None:
    for w in WANTS:
        db.save_want(w)
    sold = []
    # one card's PSA 10 price rises from $80 to $120 over six 30-day spans, ten sales in each
    for span, usd in enumerate((120, 120, 100, 100, 80, 80)):
        sold += [(1, "psa", usd, 30 * span + 10)] * 10
    sold += [(2, "psa", 1000, 10)] * 10  # a dearer card that sold only lately, at its usual price
    sold += [(1, "raw", 9, 10)] * 3  # too few sales of the card to say what is usual
    sold += [(7, "psa", 60, 10)] * 5  # too few in the 30 days for a dot
    rows: list[tuple] = [
        (f"s{i}", w, kind, "-", usd, day(age)) for i, (w, kind, usd, age) in enumerate(sold)
    ]
    # none of these is a PSA 10 sale to count: a lower grade, blocked listings, no real price
    rows += [(f"g{i}", 1, "psa", "g9", 1, day(10)) for i in range(10)]
    rows += [(f"b{i}", 1, "psa", "-", 1, day(10)) for i in range(10)]
    rows += [("inf", 1, "psa", "-", float("inf"), day(10))]
    with db.tx() as c:
        c.executemany(
            "INSERT INTO sold (item_id, want_id, kind, star, usd, date, title) "
            "VALUES (?, ?, ?, ?, ?, ?, 'sale')",
            rows,
        )
        c.executemany(
            "INSERT INTO blocked (item_id, reason) VALUES (?, 'fake')",
            [(f"b{i}",) for i in range(10)],
        )
        c.executemany(
            "INSERT INTO grading_cards (owner, line, want_id, state, grade) VALUES (?, 'x', ?, ?, ?)",
            [("me", *card) for card in HELD]
            + [("Sam", None, "graded", "PSA 8"), ("me", None, "returned", "PSA 9")],
        )
        for want, grade, guide, paid, currency in OWNED:
            DB.own(c, want, grade)
            c.execute(
                "UPDATE owned SET market_usd = ?, paid_minor = ?, paid_currency = ? WHERE want_id = ?",
                (guide, paid, currency, want),
            )
        c.executemany("INSERT INTO submissions (cost) VALUES (?)", [(100.5,), (None,)])
        c.executemany(
            "INSERT INTO snipe_results VALUES (?, ?, ?, 0, 0, '')",
            [("a", "1", "won"), ("a", "2", "lost"), ("a", "3", "lost"), ("old", "1", "lost")],
        )
        c.execute("""INSERT INTO kv VALUES ('my_snipes', '{"account": "a"}')""")
        c.executemany(
            "INSERT INTO listings (item_id, kind, want_id, title, usd, star, first_seen, last_seen, "
            "active, deal, art) VALUES (?, 'psa', ?, 't', 9, '-', ?, 'x', ?, ?, ?)",
            [
                ("d1", 1, "2026-11-20T09:00:00", 1, 1, None),  # a live deal
                ("d2", 1, "2026-11-04T10:00:00", 0, 1, None),  # sold
                ("d3", 7, "2026-12-01T10:00:00", 0, 1, None),  # ended unsold
                ("d4", 7, "2026-12-02T10:00:00", 0, 0, None),  # sold, a deal when it was alerted
                ("ct5", 1, "2026-10-01T10:00:00", 1, 1, None),  # CardTrader: on its own card only
                ("x6", 1, "2026-10-02T10:00:00", 1, 1, '{"verdict": "differs"}'),  # another card
                ("x7", 7, "2026-10-03T10:00:00", 0, 1, None),  # left the searches, no end known
                ("x8", 7, "2026-10-04T10:00:00", 0, 0, None),  # sold, alerted but never a deal
                ("x9", 7, "2026-10-05T10:00:00", 1, 0, None),  # live, no deal
            ],
        )
        c.executemany(
            "INSERT INTO outcomes (item_id, status, checked_at, first_checked_at) "
            "VALUES (?, ?, 'x', 'x')",
            [("d2", "sold"), ("d3", "unsold"), ("d4", "sold"), ("x7", "on_sale"), ("x8", "sold")],
        )
        c.executemany(
            "INSERT INTO alerts (item_id, kind, usd, deal) VALUES (?, 'psa', 9, ?)",
            [("d4", 1), ("x8", 0)],
        )


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    monkeypatch.setenv("SLEEPER_PUBLIC_URL", "https://sleeper.example")
    monkeypatch.setattr(sources, "today", lambda: NOW)
    s = config.load()
    db = DB(s.common.db_path)
    return db, TestClient(create_app(s, db), base_url="https://sleeper.example")


@pytest.fixture
def seeded(env):
    seed(env[0])
    return env


def section(db: DB, title: str) -> dict:
    return next(s for s in figures.build(db) if s["title"] == title)


def test_the_overview_has_a_tile_for_each_figure(seeded):
    sets = len(checklists.load())
    assert section(seeded[0], "Overview")["items"] == [
        {
            "label": "Sets started",
            "value": f"2 of {sets}",
            "note": f"{round(200 / sets)}% of the sets with a checklist",
        },
        {
            "label": "Sets completed",
            "value": "1 of 2",
            "note": "50% of the sets started",
            "tone": "ok",
        },
        {"label": "Owned cards worth", "value": "$110", "note": "3 of 4 cards priced"},
        {
            "label": "Gain since bought",
            "value": "+$29.50",
            "note": "2 of 4 owned cards, paid for in dollars",
        },
        {
            "label": "Grading cost",
            "value": "$100.50",
            "note": "cost entered for 1 of 2 submissions",
        },
        {"label": "Snipes won", "value": "1 of 3", "note": "2 lost"},
    ]


def test_set_completion_counts_as_the_wanted_page_does(seeded):
    db, client = seeded
    got = section(db, "Set completion")
    assert [(r["label"], r["value"], r["text"], r["share"]) for r in got["rows"]] == [
        ("FIN Borderless towns #310-314", 100, "5 of 5 (100%)", 1.0),
        ("FIC Borderless summons #194-200", 14, "1 of 7 (14%)", 0.14),
    ]
    assert got["rows"][0]["tone"] == "ok" and "tone" not in got["rows"][1]
    assert f"The {len(checklists.load())} checklists" in got["note"]
    page = client.get("/wants").text  # the same count, under the sub-set's heading
    assert "FIN Borderless towns #310-314 · 5 of 5 held" in page
    assert "FIC Borderless summons #194-200 · 1 of 7 held" in page


def test_the_price_trend_is_not_lifted_by_a_dearer_card(seeded):
    got = section(seeded[0], "Price trend by set")
    assert [p["title"] for p in got["panels"]] == ["FIN PSA 10"]  # raw and PKM had too few sales
    one = got["panels"][0]
    # the last span mixes the first card at 120% of its usual price with the dearer one at 100%:
    # a plain median of those sales would be $560, over five times the span before
    assert [(p["at"], p["value"]) for p in one["points"]] == [
        ("2026-07-21", 80),
        ("2026-08-20", 80),
        ("2026-09-19", 100),
        ("2026-10-19", 100),
        ("2026-11-18", 120),
        ("2026-12-18", 110),
    ]
    assert one["points"][-1]["label"] == "18 Dec 2026 · 110 · 20 sales in the 30 days to then"
    assert one["sentence"] == (
        "Median price level over the last 90 days is 110, up 38% on the 90 days before "
        "(3 and 3 months of sales)."
    )
    assert "100 is a card's usual price" in got["note"]


def test_paid_against_worth_compares_dollars_with_dollars(seeded):
    got = section(seeded[0], "Paid against worth")
    assert got["head"] == ["Card", "Paid", "Worth", "Gain"]
    assert got["rows"] == [
        ["Brassle Summon FIC #194 · FIN", "$20", "$50", "+$30 (+150%)"],
        ["Tin Heron 12/99 · PKM", "$20.50", "$20", "-$0.50 (-2%)"],  # two copies at $10
    ]
    assert got["note"].startswith("Covers 2 of 4 owned cards")
    assert "Left out: 1 card paid for in another currency." in got["note"]


def test_only_the_highest_and_lowest_gains_are_listed(seeded):
    db = seeded[0]
    for n in range(12):  # with those seeded, 14 cards to compare
        want = db.save_want({"set": "PKM", "who": f"Fen Sprite {n}", "q": "fen sprite"})
        with db.tx() as c:
            DB.own(c, want, "Raw")
            c.execute(
                "UPDATE owned SET market_usd = ?, paid_minor = 10000, paid_currency = 'USD' "
                "WHERE want_id = ?",
                (100 + n, want),
            )
    got = section(db, "Paid against worth")
    assert [r[0] for r in got["rows"]] == [
        "Brassle Summon FIC #194 · FIN",
        *(f"Fen Sprite {n} · PKM" for n in (11, 10, 9, 8)),
        *(f"Fen Sprite {n} · PKM" for n in (3, 2, 1, 0)),
        "Tin Heron 12/99 · PKM",
    ]
    assert "the 5 highest gains and the 5 lowest" in got["note"]


def test_owned_cards_with_no_price_have_no_worth_tile(env):
    db = env[0]
    with db.tx() as c:
        DB.own(c, db.save_want({"set": "PKM", "who": "Fen Sprite", "q": "fen sprite"}), "Raw")
    assert section(db, "Overview")["items"] == []


def test_grading_results_are_my_own_cards(seeded):
    got = section(seeded[0], "Grading results")
    assert [(r["label"], r["value"]) for r in got["rows"]] == [("PSA 10", 3), ("PSA 9", 1)]
    assert got["note"].startswith("Your own cards that came back graded, 4 so far, with 1 more")


def test_deals_are_the_live_ones_and_those_that_ended(seeded):
    got = section(seeded[0], "Deals found per set")
    assert [(r["label"], r["value"], r["text"]) for r in got["rows"]] == [
        ("FIN", 2, "2, 1 live"),
        ("PKM", 2, "2"),
    ]
    assert got["note"].startswith(
        "4 eBay listings found as a deal since 4 November 2026: 1 live now and 3 that have ended."
    )


def test_sales_accepted_for_a_printing_count_as_its_psa_10s(env):
    db = env[0]
    want = db.save_want({"set": "PKM", "who": "Fen Sprite 15/99", "q": "fen sprite"})
    stamp = market.identity(db.want(want))
    with db.tx() as c:
        c.execute(
            "INSERT INTO report_data VALUES (?, 'guide', ?, 0, ?)", (want, stamp, '{"id": "p1"}')
        )
        c.executemany(
            "INSERT INTO report_sales VALUES (?, ?, ?, 'guide', '-', 50, ?, 'sale', 'p1')",
            [(f"r{n}", want, stamp, day(30 * (n % 4) + 5)) for n in range(40)],
        )
    got = section(db, "Price trend by set")
    assert [(p["title"], len(p["points"])) for p in got["panels"]] == [("PKM PSA 10", 4)]
    with db.tx() as c:  # its own sold rows are the same card's: at $100 they are twice its usual
        c.executemany(
            "INSERT INTO sold VALUES (?, ?, 'psa', '-', 100, ?, 'sale')",
            [(f"own{n}", want, day(125)) for n in range(10)],
        )
    levels = [200, 100, 100, 100, 100]
    points = section(db, "Price trend by set")["panels"][0]["points"]
    assert [p["value"] for p in points] == levels
    # a sibling printing's are its own card: at a steady $500 they leave the levels as they were
    other = db.save_want({"set": "PKM", "who": "Fen Sprite 15/99 foil", "q": "x", "family": want})
    stamp = market.identity(db.want(other))
    with db.tx() as c:
        c.execute(
            "INSERT INTO report_data VALUES (?, 'guide', ?, 0, ?)", (other, stamp, '{"id": "p2"}')
        )
        c.executemany(
            "INSERT INTO report_sales VALUES (?, ?, ?, 'guide', '-', 500, ?, 'sale', 'p2')",
            [(f"q{n}", other, stamp, day(5)) for n in range(40)],
        )
    points = section(db, "Price trend by set")["panels"][0]["points"]
    assert [p["value"] for p in points] == levels


def test_an_empty_database_gives_every_section_its_empty_words(env):
    db, client = env
    sections = figures.build(db)
    assert [(s["kind"], s["title"], s["empty"]) for s in sections] == [
        ("stats", "Overview", "Nothing to count yet."),
        ("bars", "Set completion", "No set with a checklist has a card held yet."),
        ("trend", "Price trend by set", "Not enough sales yet to show a trend."),
        (
            "table",
            "Paid against worth",
            "No owned card has a price paid in dollars and a worth yet. "
            "Enter what you paid on Owned.",
        ),
        ("bars", "Grading results", "No card has come back graded yet."),
        ("bars", "Deals found per set", "No deal found yet."),
    ]
    filled = [s[key] for s in sections for key in ("items", "rows", "panels") if key in s]
    assert filled == [[]] * 6
    assert all("note" not in s for s in sections)
    page = client.get("/reports").text
    assert all(s["empty"] in page for s in sections)


def test_a_sale_with_no_date_set_or_place_in_the_ledger_is_left_out(env):
    db = env[0]
    fen = {"who": "Fen Sprite", "q": "fen sprite"}
    db.save_want(fen)  # no set
    with db.tx() as c:
        c.executemany(
            "INSERT INTO sold (item_id, want_id, kind, star, usd, date, title) "
            "VALUES (?, ?, ?, '-', 5, ?, 'sale')",
            [(f"n{i}", 1, "psa", day(30 * (i % 4) + 1)) for i in range(40)]
            + [("bad", 1, "psa", "soon"), ("gone", 99, "psa", day(1)), ("odd", 1, "extra", day(1))],
        )
    assert section(db, "Price trend by set")["panels"] == []
    db.save_want(fen | {"set": "PKM", "family": 7}, 1)  # its sales are its family's from now on
    assert section(db, "Price trend by set")["panels"] == []
    db.save_want(fen | {"set": "PKM"}, 1)
    db.save_want(fen | {"family": 1})  # a sibling with no set leaves its family's where it is
    assert [p["title"] for p in section(db, "Price trend by set")["panels"]] == ["PKM PSA 10"]


def test_the_page_draws_the_sections_above_the_card_table_and_the_phone_reads_them(seeded):
    db, client = seeded
    r = client.get("/reports")
    assert r.status_code == 200
    titles = [s["title"] for s in figures.build(db)]
    at = [r.text.index(f">{title}</h") for title in titles + ["Market reports", "Sale prices"]]
    assert at == sorted(at)
    assert 'id="market"' in r.text and 'action="/reports#market"' in r.text  # filters stay there
    got = client.get("/api/v1/reports").json()
    assert dt.datetime.fromisoformat(got["generated"])
    assert got["sections"] == figures.build(db) == json.loads(FIXTURE.read_text())["sections"]
