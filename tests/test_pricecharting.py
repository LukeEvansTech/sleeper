"""Sold prices from PriceCharting: the right page for a print, the right sales on it, and manners."""

import json
import urllib.error

import pytest
from sleeper import config
from sleeper import pricecharting as pc
from sleeper.db import DB

FOIL = {"set": "FIN", "who": "Buster Sword FIN #351 Borderless", "q": "x", "foil": True}
PRODUCTS = [
    ["Buster Sword [Borderless] #351", "buster-sword-borderless-351"],
    ["Buster Sword [Borderless Foil] #351", "buster-sword-borderless-foil-351"],
    ["Buster Sword #255", "buster-sword-255"],
]


def row(item, usd, title, date="2026-12-01"):
    return (
        f'<tr id="ebay-{item}"><td class="date">{date}</td><td class="title">'
        f'<a class="js-ebay-completed-sale" href="x">\n {title}</a> [eBay]</td>'
        f'<td><span class="js-price" >${usd}</span></td></tr>'
    )


def page(*rows):
    return (
        '<div class="completed-auctions-used">' + row("9", "1.00", "Buster Sword raw") + "</div>"
        '<div class="completed-auctions-manual-only">' + "".join(rows) + "</div>"
        '<div class="completed-auctions-grade-three">' + row("8", "2.00", "x PSA 3") + "</div>"
    )


def want(who, game="PKM", **more):
    return {"set": game, "who": who, "q": "x", **more}


@pytest.mark.parametrize(
    "w, card",
    [
        (FOIL, ("magic-final-fantasy", "351")),
        (
            want("Fang, Fearless L'Cie fin #526 borderless, surge foil", "FIN"),
            ("magic-final-fantasy", "526"),
        ),
        (want("Mewtwo GX 78 · Shining Legends (Secret Rare)"), ("pokemon-shining-legends", "78")),
        (want("Magikarp 203/193 · Paldea Evolved"), ("pokemon-paldea-evolved", "203")),
        (want("Cleffa 005/197 · Obsidian Flames"), ("pokemon-obsidian-flames", "5")),
        (want("Eevee (JP) 210/184 · VMAX Climax"), ("pokemon-japanese-vmax-climax", "210")),
        (
            want("Detective Pikachu (JP) 098/SV-P · Scarlet & Violet Promo JP"),
            ("pokemon-japanese-promo", "98"),
        ),
        (want("BT7-030 SS2 Trunks", "DBS"), ("dragon-ball-super-assault-of-the-saiyans", "bt7-30")),
        (want("Kobeni · 046 R★★", "CSM"), None),
        (want("Ultima PSS5 #1 Promo", "FIN"), None),
    ],
)
def test_set_and_number(w, card):
    assert pc.card_of(w) == card


def test_the_foil_page_of_the_number():
    assert [u for _, u in pc.pages_of(FOIL, PRODUCTS)] == ["buster-sword-borderless-foil-351"]
    twice = PRODUCTS + [["Buster [Borderless Foil] #351", "buster-borderless-foil-351"]]
    assert len(pc.pages_of(FOIL, twice)) == 2
    surge = want("Tidus FIC #213 Borderless, Surge Foil", "FIN")
    both = [["Tidus [Borderless Foil] #213", "x"], ["Tidus [Borderless Surge Foil] #213", "y"]]
    assert [u for _, u in pc.pages_of(surge, both)] == ["y"]
    assert [u for _, u in pc.pages_of(surge, both[:1])] == ["x"]
    assert [u for _, u in pc.pages_of(want("Tidus FIC #213 Borderless", "FIN"), both)] == ["x"]


def test_a_promo_number_needs_the_name():
    w = want("Eevee 173 · Scarlet & Violet Promo")
    found = pc.pages_of(w, [["Pikachu #173", "a"], ["Eevee #173", "b"], ["Eevee V #173 ", "c"]])
    assert ("Pikachu #173", "a") not in found and ("Eevee #173", "b") in found


def test_only_the_psa_10_tab_and_this_print():
    rows = pc.sales(
        page(
            row("1", "1,240.50", "Buster Sword 351 Foil PSA 10"),
            row("2", "90.00", "Buster Sword 351 PSA 10"),
            row("3", "80.00", "Buster Sword 351 Foil PSA 10 Japanese"),
        )
    )
    assert [r["item_id"] for r in rows] == ["1", "2", "3"] and rows[0]["usd"] == 1240.5
    assert [r["item_id"] for r in pc.keep(FOIL, "Buster Sword [Borderless Foil] #351", rows)] == [
        "1",
        "2",
    ]
    assert [r["item_id"] for r in pc.keep(FOIL, "Buster Sword [Borderless] #351", rows)] == ["1"]


def test_a_sale_far_below_the_rest_is_dropped():
    rows = [
        {"item_id": str(n), "usd": usd, "title": "Mewtwo GX PSA 10", "date": "2026-12-01"}
        for n, usd in enumerate([6300, 5858, 6500, 6800, 1398])
    ]
    assert [r["usd"] for r in pc.keep(want("Mewtwo GX 78 · X"), "x", rows)] == [
        6300,
        5858,
        6500,
        6800,
    ]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    monkeypatch.setattr(pc, "PAUSE", 0)
    s = config.load()
    db = DB(s.common.db_path)
    db.save_want(FOIL)
    sent = []
    monkeypatch.setattr(pc.notify, "send", lambda _u, title, *a, **k: sent.append(title) or "sent")
    return s, db, sent


def test_the_set_first_then_the_card_then_nothing(env):
    s, db, _ = env
    asked = []

    def get(path):
        asked.append(path)
        if path.startswith("/console/"):
            first = path.endswith("cursor=0")
            names = PRODUCTS[:1] if first else PRODUCTS[1:]
            found = [{"productName": n, "productUri": u} for n, u in names]
            return json.dumps({"products": found, "cursor": "150" if first else ""})
        return page(row("1", "240.00", "Buster Sword 351 Foil PSA 10"))

    for _ in range(3):
        pc.tick(db, s, get)
    assert asked[2:] == ["/game/magic-final-fantasy/buster-sword-borderless-foil-351"]
    assert [tuple(r) for r in db.all("SELECT item_id, want_id, kind, star, usd FROM sold")] == [
        ("1", 1, "psa", "-", 240.0)
    ]
    db.run("UPDATE price_reads SET read_at = datetime('now', '-1 day')")
    pc.tick(db, s, get)
    assert len(asked) == 4 and db.one("SELECT count(*) AS n FROM sold")["n"] == 1


def test_a_refusal_stops_it_for_a_day_and_says_so_once(env):
    s, db, sent = env
    asked = []

    def refuse(path):
        asked.append(path)
        raise urllib.error.HTTPError(path, 403, "no", {}, None)

    pc.tick(db, s, refuse)
    pc.tick(db, s, refuse)
    assert len(asked) == 1 and sent == ["Problem: no new sold prices"]
    db.put(pc.REFUSED, "2026-01-01T00:00:00+00:00")
    pc.tick(db, s, refuse)
    assert len(asked) == 2 and len(sent) == 1


def test_an_unknown_set_is_kept_as_empty(env):
    s, db, sent = env

    def get(path):
        raise urllib.error.HTTPError(path, 404, "no", {}, None)

    pc.tick(db, s, get)
    assert db.one("SELECT products FROM price_sets")["products"] == "[]"
    assert pc.step(db, get) == "" and not sent
