"""Sold prices from PriceCharting: the right page for a print, the right sales on it, and manners."""

import json
import urllib.error
from email.message import Message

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
    plain = want("Tidus FIC #213 Non-Surge Foil", "FIN")
    assert [u for _, u in pc.pages_of(plain, both)] == ["x"]
    assert not pc.pages_of(plain, both[1:])
    assert [u for _, u in pc.pages_of(surge, both[:1])] == ["x"]
    # The bundled printing identifies Tidus #213 as surge. Without a matching name, the
    # same number alone must still prefer the plain page.
    assert [u for _, u in pc.pages_of(want("Tidus FIC #213 Borderless", "FIN"), both)] == ["y"]
    other = want("Surge of Brilliance FIC #213 Borderless", "FIN")
    assert [u for _, u in pc.pages_of(other, both)] == ["x"]


def test_a_promo_number_needs_the_whole_name():
    w = want("Eevee 173 · Scarlet & Violet Promo")
    assert pc.pages_of(w, [["Pikachu #173", "a"], ["Eevee #173", "b"], ["Eevee V #173", "c"]]) == [
        ("Eevee #173", "b")
    ]
    assert not pc.pages_of(want("Eevee V 173 · Sword & Shield Promo"), [["Eevee #173", "b"]])


def test_a_dragon_ball_number_has_no_hash():
    sold = [["Broly [SPR] BT7-115", "spr"], ["Broly BT7-115", "sr"], ["Booster Box ", "box"]]
    assert pc.pages_of(want("BT7-115 Broly (SR)", "DBS"), sold) == [("Broly BT7-115", "sr")]
    assert pc.pages_of(want("BT7-115 Broly", "DBS"), sold) == [("Broly [SPR] BT7-115", "spr")]


def test_the_finish_and_language_asked_for():
    for said in ("Non-foil", "Non - Foil", "Not Foil"):
        plain = want(f"Buster Sword FIN #351 {said}", "FIN")
        assert [u for _, u in pc.pages_of(plain, PRODUCTS)] == ["buster-sword-borderless-351"]
    japanese = {"item_id": "1", "usd": 9.0, "title": "Eevee 210 Japanese PSA 10", "date": ""}
    assert pc.keep(want("Eevee (JP) 210/184 · VMAX Climax"), "Eevee #210", [japanese])
    both = [["Pikachu #25", "a"], ["Pikachu [Reverse Holo] #25", "b"]]
    assert pc.pages_of(want("Pikachu 025/165 · SV: 151 (Reverse Holo)"), both)[0][1] == "b"
    assert pc.pages_of(want("Pikachu 025/165 · SV: 151"), both) == [("Pikachu #25", "a")]
    for finish, uri in (("Reverse Holofoil", "b"), ("Holofoil", "a"), ("Normal", "a")):
        w = want("Pikachu 025/165 · SV: 151", pokemon_finish=finish)  # as a catalogue want has it
        assert [u for _, u in pc.pages_of(w, both)] == [uri], finish
    assert pc.card_of(want("Eevee 210/184 · VMAX Climax", lang="japanese"))[0] == (
        "pokemon-japanese-vmax-climax"
    )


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


def test_raw_sales_come_from_the_same_page_for_a_want_that_looks_for_them(env):
    _, db, _ = env
    asked = []
    raw = [
        row("21", "40.00", "Buster Sword 351 Foil NM"),
        row("22", "35.00", "Buster Sword 351 NM"),  # no foil in its title
        row("23", "90.00", "Buster Sword 351 Foil CGC 9"),
        row("24", "30.00", "Buster Sword 351 Foil lot"),
    ]

    def get(path):
        asked.append(path)
        return page(row("1", "240.00", "Buster Sword 351 Foil PSA 10")).replace(
            row("9", "1.00", "Buster Sword raw"), "".join(raw)
        )

    pages = [("Buster Sword [Borderless Foil] #351", "b")]
    w = FOIL | {"_id": 1, "nostar": True}
    assert pc.read_card(db, w, "x", pages, get) == 1  # it looks for slabs only
    assert pc.read_card(db, w | {"rawq": "buster sword -lot"}, "x", pages, get) == 1
    assert pc.read_card(db, w | {"rawq": "buster sword", "raw": False}, "x", pages, get) == 0
    sold = db.all("SELECT item_id, kind, star, usd FROM sold ORDER BY usd")
    assert [tuple(r) for r in sold] == [("21", "raw", "-", 40.0), ("1", "psa", "-", 240.0)]
    assert len(asked) == 3

    db.run("DELETE FROM sold")  # a want whose raw copies come from TCGplayer alone counts too
    tcg = FOIL | {"_id": 1, "tcgplayer": 5}
    assert pc.read_card(db, tcg, "x", pages, get) == 3  # no -lot to drop 24


def test_a_raw_card_read_as_another_language_is_no_sale(env):
    _, db, _ = env
    for n in "123":
        db.run(
            "INSERT INTO listings (item_id, kind, want_id, title, usd, star, first_seen, last_seen, "
            "slab) VALUES (?, 'raw', 1, 't', 9, '-', '', '', ?)",
            n,
            json.dumps({"card_lang": "JAPANESE", "sure": True}),
        )
    prices = {"1": 120, "2": 130, "3": 140, "4": 35, "5": 36}  # nor do they set the floor
    raw = "".join(row(n, usd, "Buster Sword 351 Foil") for n, usd in prices.items())
    html = page().replace(row("9", "1.00", "Buster Sword raw"), raw)
    w = FOIL | {"_id": 1, "nostar": True, "rawq": "buster sword"}
    assert pc.read_card(db, w, "x", [("a [Foil] #351", "a")], lambda _p: html) == 2
    assert [r["item_id"] for r in db.all("SELECT item_id FROM sold ORDER BY item_id")] == ["4", "5"]


def test_one_unreadable_tab_keeps_the_sales_of_the_other(env):
    _, db, _ = env
    w = FOIL | {"_id": 1, "nostar": True, "rawq": "buster sword"}
    whole = page(row("1", "240.00", "Buster Sword 351 Foil PSA 10")).replace("raw<", "351 Foil<")
    no_raw = whole.replace("completed-auctions-used", "x")
    assert pc.read_card(db, w, "x", [("a [Foil] #351", "a")], lambda _p: no_raw) == 1
    no_psa = whole.replace("completed-auctions-manual-only", "x")
    with pytest.raises(ValueError):  # still a failed read, which the alert counts
        pc.read_card(db, w, "x", [("a [Foil] #351", "a")], lambda _p: no_psa)
    assert [r["kind"] for r in db.all("SELECT kind FROM sold ORDER BY kind")] == ["psa", "raw"]


def test_a_sale_of_the_other_finish_or_an_excluded_word_is_dropped():
    def kept(w, title):
        row = {"item_id": "1", "usd": 9.0, "date": "", "title": title}
        return bool(pc.keep(w, "Buster Sword [Borderless Foil] #351", [row]))

    w = FOIL | {"q": "buster sword psa 10 -(lot, bundle)"}
    assert kept(w, "Buster Sword 351 Foil PSA 10")
    assert not kept(w, "Buster Sword 351 Non-Foil PSA 10")
    assert not kept(w, "Buster Sword 351 Foil PSA 10 Lot of 2")
    assert not kept(want("Tidus FIC #213 Surge Foil", "FIN"), "Tidus 213 Non-Foil PSA 10")
    plain = want("Buster Sword FIN #351 Non-foil", "FIN")
    assert kept(plain, "Buster Sword 351 PSA 10") and not kept(plain, "Buster Sword Foil PSA 10")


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
    db.run("UPDATE price_sets SET tried_at = '2026-01-01 00:00:00'")
    pc.tick(db, s, refuse)
    assert len(asked) == 2 and len(sent) == 1


def test_an_unknown_set_is_kept_as_empty(env):
    s, db, sent = env

    def get(path):
        raise urllib.error.HTTPError(path, 404, "no", {}, None)

    pc.tick(db, s, get)
    assert db.one("SELECT products FROM price_sets")["products"] == "[]"
    assert pc.step(db, get) == "" and not sent


def test_a_set_that_fails_does_not_hold_up_the_cards(env):
    s, db, sent = env
    db.save_want(want("Mewtwo GX 78 · Shining Legends"))
    asked = []

    def get(path):
        asked.append(path)
        if "final-fantasy" in path:
            raise urllib.error.HTTPError(path, 503, "busy", {}, None)
        if path.startswith("/console/"):
            return json.dumps(
                {"products": [{"productName": "Mewtwo GX #78", "productUri": "m-78"}]}
            )
        return page(row("1", "6,300.00", "Mewtwo GX 78 PSA 10"))

    for _ in range(4):
        pc.tick(db, s, get)
    assert len(asked) == 3 and asked[-1] == "/game/pokemon-shining-legends/m-78" and not sent


def test_a_broken_list_keeps_last_weeks(env):
    s, db, _ = env
    db.run(
        "INSERT INTO price_sets VALUES ('magic-final-fantasy', ?, '2026-01-01 00:00:00', "
        "'2026-01-01 00:00:00')",
        json.dumps(PRODUCTS),
    )
    pc.tick(db, s, lambda path: "<html>")
    assert json.loads(db.one("SELECT products FROM price_sets")["products"]) == PRODUCTS
    asked = []
    pc.tick(db, s, lambda path: asked.append(path) or page())
    assert asked == ["/game/magic-final-fantasy/buster-sword-borderless-foil-351"]


def test_rejected_listings_and_deleted_wants_add_no_sale(env):
    _, db, _ = env
    rows = [
        {"item_id": i, "star": "-", "usd": 9.0, "date": "2026-12-01", "title": "t"} for i in "123"
    ]
    db.run("INSERT INTO blocked (item_id, reason) VALUES ('1', 'x')")
    db.run(
        "INSERT INTO listings (item_id, kind, want_id, title, usd, star, first_seen, last_seen, art) "
        "VALUES ('2', 'psa', 1, 't', 9, '-', '', '', ?)",
        json.dumps({"verdict": "differs"}),
    )
    assert pc.store(db, FOIL | {"_id": 1}, rows) == 1
    assert [r["item_id"] for r in db.all("SELECT item_id FROM sold")] == ["3"]
    assert pc.store(db, FOIL | {"_id": 99}, [rows[0] | {"item_id": "4"}]) == 0


@pytest.mark.parametrize(
    "broken", [urllib.error.HTTPError("x", 404, "no", Message(), None), TimeoutError()]
)
def test_one_broken_page_keeps_the_sales_of_the_other(env, broken):
    _, db, _ = env

    def get(path):
        if path.endswith("/b"):
            raise broken
        return page(row("1", "240.00", "Buster Sword 351 Foil PSA 10"))

    pages = [("b [Foil] #1", "b"), ("a [Foil] #1", "a")]
    assert pc.read_card(db, FOIL | {"_id": 1}, "x", pages, get) == 1


def test_a_failed_alert_is_tried_at_the_next_refusal(env, monkeypatch):
    s, db, _ = env
    sends = []
    monkeypatch.setattr(pc.notify, "send", lambda *a, **k: sends.append(1) or "failed")

    def refuse(path):
        raise urllib.error.HTTPError(path, 429, "no", {}, None)

    for _ in range(2):
        pc.tick(db, s, refuse)
        db.put(pc.REFUSED, "2026-01-01T00:00:00+00:00")
        db.run("DELETE FROM price_sets")
    assert len(sends) == 2


def test_an_hour_of_pages_it_cannot_read_is_a_refusal(env):
    s, db, sent = env
    for n in range(pc.MAX_FAILED + 5):
        db.save_want(want(f"Mewtwo GX 78{n} · Shining Legends"))
    names = [{"productName": f"Mewtwo GX #78{n}", "productUri": f"m-{n}"} for n in range(40)]
    asked = []

    def get(path):
        asked.append(path)
        if path.startswith("/console/"):
            return json.dumps({"products": names})
        return "<html>Are you a robot?</html>"

    for _ in range(pc.MAX_FAILED + 10):
        pc.tick(db, s, get)
    assert len(asked) == pc.MAX_FAILED + 2 and sent == ["Problem: no new sold prices"]
    db.put(pc.REFUSED, "2026-01-01T00:00:00+00:00")
    pc.tick(db, s, lambda path: page())  # no sales, but a page it can read
    assert not any(db.get(k, None) for k in (pc.REFUSED, pc.TOLD, pc.FAILED))


def test_sales_in_a_new_layout_are_not_taken_for_none():
    assert not pc.sales(page())
    with pytest.raises(ValueError):
        pc.sales(page(row("1", "9.00", "x PSA 10").replace("js-price", "price")))
