"""Every list page switches between its table and pictures grouped by franchise; Owned is one press."""

import os
import re

import pytest
from fastapi.testclient import TestClient
from sleeper import api, cards, config, grading, sweep
from sleeper.db import DB
from sleeper.web import create_app

IMG = "https://i.ebayimg.com/images/g/x/s-l140.jpg"


class FakeBrowser:
    def __init__(self, rows):
        self.rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def search(self, url):
        return [] if "LH_Sold" in url else self.rows

    def item_photos(self, _item_id):
        return []


@pytest.fixture(name="env")
def fixture_env(tmp_path, monkeypatch):
    for k in [k for k in os.environ if k.startswith("SLEEPER_")]:
        monkeypatch.delenv(k)
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    monkeypatch.setenv("SLEEPER_PUBLIC_URL", "https://sleeper.example")
    monkeypatch.setattr(sweep.notify, "send", lambda *a, **k: "sent")
    s = config.load()
    db = DB(s.common.db_path)
    c = TestClient(create_app(s, db), base_url="https://sleeper.example")
    c.put("/api/refs/a.jpg", content=b"x" * 2000)
    wants = [
        {"set": "DBS", "who": "Vegito", "q": "v", "refs": ["a.jpg"], "max": {"any": 900}},
        {"set": "FIN", "who": "Tifa FIN #520", "q": "t", "id": "no-such-card"},
        {"set": "ZZZ", "who": "Mystery", "q": "m", "id": "no-such-card"},
    ]
    c.post("/api/import", json={"wants": wants})
    text = "PSA 10 Vegito BT7-118 SPR $500.00 +$5.64 delivery 111"
    rows = [{"id": "111", "title": "PSA 10 Vegito", "price": "$500.00", "text": text, "img": IMG}]
    sweep.run(db, s, browser=lambda: FakeBrowser(rows))
    return db, c


@pytest.mark.parametrize(
    "tag, text, name",
    [
        ("FIN", "", "Final Fantasy"),
        ("fic", "", "Final Fantasy"),
        ("TLA", "", "Avatar: The Last Airbender"),
        ("HOB", "", "The Lord of the Rings"),
        ("PKM", "", "Pokémon"),
        ("DUNE", "", "Dune"),
        ("SLD", "Thumper SLD #2924 Secret Lair x Dune", "Dune"),
        ("MIKU", "", "Hatsune Miku"),
        ("", "Magic the Gathering Final Fantasy Through the Ages", "Final Fantasy"),
        ("", "Pokemon Japanese SV", "Pokémon"),
        ("XYZ", "", "Other"),
        ("", "", "Other"),
    ],
)
def test_one_function_names_the_franchise(tag, text, name):
    assert cards.franchise(tag, text) == name


def test_other_comes_last_and_tile_order_is_kept():
    tiles = [
        {"franchise": f, "n": i} for i, f in enumerate(["Other", "Pokémon", "Other", "Pokémon"])
    ]
    got = cards.grouped(tiles)
    assert [g for g, _ in got] == ["Pokémon", "Other"] and [t["n"] for t in got[1][1]] == [0, 2]


@pytest.mark.parametrize("path", ["/", "/wants", "/owned", "/ended", "/grading"])
def test_every_list_page_has_the_switch_and_a_cards_view(env, path):
    _db, client = env
    table = client.get(path)
    assert table.status_code == 200 and 'aria-label="View"' in table.text
    page = client.get(path, params={"view": "cards"})
    assert page.status_code == 200
    link = path if path == "/wants" else path + "?view=cards"  # Wants opens in cards
    assert '<a href="' + link + '" aria-current="true">Cards</a>' in page.text


def test_deals_in_cards_group_by_franchise_and_link_to_the_deal(env):
    _db, client = env
    page = client.get("/?show=all&view=cards").text
    assert "<h2>Dragon Ball Super</h2>" in page and "<table" not in page
    tile = page.split('id="deal-111-psa">', 1)[1].split("</li>", 1)[0]
    photo, detail = tile.split('<a class="cell-link" href="/deal/111/psa">')
    assert 'src="https://i.ebayimg.com/images/g/x/s-l500.jpg" alt="Vegito"' in photo
    assert 'src="https://i.ebayimg.com/images/g/x/s-l1600.jpg"' in photo and "popover" in photo
    assert "Vegito" in detail and "$506" in detail and "<button" not in detail
    # the filter form and the switch both keep the other choice
    assert '<input type="hidden" name="view" value="cards">' in page
    assert '<a href="/?show=all">Table</a>' in page


def test_wants_in_cards_put_an_unknown_set_under_other_last(env):
    _db, client = env
    page = client.get("/wants?view=cards").text
    heads = ["<h2>Dragon Ball Super</h2>", "<h2>Final Fantasy</h2>", "<h2>Other</h2>"]
    assert [page.index(h) for h in heads] == sorted(page.index(h) for h in heads)
    assert page.index("<h2>Other</h2>") < page.index('id="want-3"')


def test_owned_and_grading_cards_link_where_their_rows_do(env):
    db, client = env
    db.mark_owned(2, "PSA 10")
    page = client.get("/owned?view=cards").text
    tile = page.split('id="own-2">', 1)[1].split("</li>", 1)[0]
    assert '<a class="cell-link" href="/wants/2"' in tile and "Tifa" in tile
    assert "<h2>Final Fantasy</h2>" in page
    grading.add_cards(db, "2025 Pokemon Japanese SV 001 Pikachu", grading.ME, None)
    page = client.get("/grading?view=cards&owner=mine").text
    assert '<a href="/grading?owner=mine">Table</a>' in page
    assert "<h2>Pokémon</h2>" in page and 'href="/grading/cards/1"' in page


def test_the_edit_page_offers_owned_at_the_top_at_psa_10(env):
    db, client = env
    page = client.get("/wants/2").text
    form = page.index(
        '<form class="row" method="post" action="/wants/2/owned" aria-label="Mark as owned">'
    )
    assert form < page.index('<form class="panel" method="post" action="/wants">')
    assert 'name="grade"\n    value="PSA 10"' in page or 'name="grade" value="PSA 10"' in page
    assert '<button class="btn primary" type="submit">Owned</button>' in page
    r = client.post("/wants/2/owned", data={"grade": "PSA 10"}, follow_redirects=False)
    assert r.status_code == 303 and db.owned()[2]["grade"] == "PSA 10"
    page = client.get("/wants/2").text
    assert "/wants/2/owned" not in page and "Want again" in page


@pytest.mark.parametrize(
    "tag, title, label",
    [
        ("FIN", "PSA 10 Cloud Strife 0520 Borderless-Surge Foil", "Surge foil"),
        ("HOB", "FOIL (NONE SURGE FOIL) Example", "Foil"),
        ("HOB", "Example non-surge", "Foil not stated"),
        ("FCA", "PSA 10 Sephiroth the Savior Through the Ages Foil", "Foil"),
        ("FCA", "PSA 10 Sephiroth the Savior Through the Ages Non-Foil", "Non-foil"),
        ("FIN", "Tifa Lockhart borderless regular NM", "Non-foil"),
        ("FIN", "PSA 10 Sephiroth 382 Borderless", "Foil not stated"),
        ("PKM", "PSA 10 Pikachu ex foil", ""),
    ],
)
def test_a_magic_listing_says_its_finish(tag, title, label):
    assert cards.finish({"want": {"set": tag}, "title": title}) == label


def test_the_finish_is_the_caption_under_a_magic_tile():
    row = {
        "item_id": "1",
        "kind": "psa",
        "img": IMG,
        "title": "Cloud surge foil",
        "want": {"set": "FIN", "who": "Cloud"},
    }
    foil = '<span class="badge">Surge foil</span></span>'
    assert cards.listing_tiles([row], lambda u, _w: u)[0]["caption"] == f'<span class="row">{foil}'
    held = cards.listing_tiles([row | {"mark": "Have <raw"}], lambda u, _w: u)[0]["caption"]
    assert held == f'<span class="row"><span class="badge ok">Have &lt;raw</span>{foil}'


def test_wants_run_by_franchise_print_set_and_card_number_or_by_name():
    names = [
        "Snapcaster Mage SLD #808 Secret Lair bonus",
        "Yojimbo (Solitude) SLD #7004 Secret Lair x Final Fantasy",
        "Meteorfall SLD #1862 Secret Lair x Final Fantasy",
        "Zidane FIN #550 Borderless",
        "Aerith FIN #0519 Borderless",
        "Tidus FCA #58 Through the Ages",
    ]
    wants = [{"set": "SLD" if "SLD" in n else "FIN", "who": n, "_enabled": True} for n in names]
    wants.append({"set": "FIN", "who": "Paused FIN #1", "_enabled": False})
    got = [w["who"].split()[0] for w in sorted(wants, key=cards.want_order)]
    # Final Fantasy before Other; FCA before FIN; 519 before 550; a paused want last
    assert got == ["Tidus", "Aerith", "Zidane", "Meteorfall", "Yojimbo", "Snapcaster", "Paused"]
    by_name = [
        w["who"].split()[0] for w in sorted(wants, key=lambda w: cards.want_order(w, "name"))
    ]
    assert by_name == ["Aerith", "Meteorfall", "Snapcaster", "Tidus", "Yojimbo", "Zidane", "Paused"]
    ua = [{"who": "Levi", "cards": c} for c in ("UE10BT/AOT-1-042_p1 SR", "UE10BT/AOT-1-011_p2 SR")]
    assert [w["cards"][13:16] for w in sorted(ua, key=cards.want_order)] == ["011", "042"]
    pkm = [{"set": "PKM", "who": f"Pikachu ex {n}/217 · Ascended Heroes"} for n in (277, 276)]
    assert [w["who"][11:14] for w in sorted(pkm, key=cards.want_order)] == ["276", "277"]

    def numbers(wants):
        return [cards.want_order(w)[5] for w in sorted(wants, key=cards.want_order)]

    mixed = [
        {"set": "FIN", "who": "Zidane FIN #550"},
        {"set": "FIN", "who": "Aerith FIN", "cards": "519"},
    ]
    assert numbers(mixed) == ["000519", "000550"]  # a number from either box compares alike
    in_name = [{"set": "EVA", "who": "Asuka EVA-1-082"}, {"set": "EVA", "who": "Rei EVA-1-005"}]
    assert numbers(in_name) == ["000005", "000082"]
    pkm[0]["cards"] = "277/217"
    assert numbers(pkm) == ["000276", "000277"]  # the sub-set holds with Card numbers filled in
    loose = [
        {"who": "Odin", "cards": "7004"},
        {"who": "Ramuh", "cards": "58"},
        {"who": "Ixion #100"},
    ]
    assert numbers(loose) == ["000058", "000100", "007004"]  # any length, not only three digits
    typed = [{"set": "PKM", "who": "Eevee", "cards": c} for c in ("277/217", "58/217")]
    assert numbers(typed) == ["000058", "000277"]  # the numerator, not the set's size


def test_todays_deals_lead_the_deals_list_once(env):
    db, client = env
    head = "Today&#39;s deals"
    for view in ("", "&view=cards"):  # the deal seen today comes under the heading, drawn once
        page = client.get("/?show=deals" + view).text
        every = client.get("/?show=all" + view).text
        # The preview links to this deal before the grouped results begin.
        results = page.split("</fk-loupe>", 1)[1]
        assert results.index(head) < results.index("/deal/111/psa") and head not in every
        assert page.count("/deal/111/psa") == every.count("/deal/111/psa")
    with db.tx() as c:
        c.execute("UPDATE listings SET first_seen = '2026-11-08T12:00:00'")
    page = client.get("/").text
    assert head not in page and "/deal/111/psa" in page


def test_deal_preview_uses_the_filtered_page_and_the_existing_price(env):
    _db, client = env
    page = client.get("/").text
    preview = page.split("<fk-loupe", 1)[1].split("</fk-loupe>", 1)[0]
    assert 'class="loupe loupe-tall"' in preview
    assert 'href="/deal/111/psa"' in preview and "Vegito" in preview
    assert 'src="https://i.ebayimg.com/images/g/x/s-l500.jpg"' in preview
    assert "$506" in preview and "With delivery" in preview
    assert "Official art" not in preview and "<form" not in preview
    assert "<fk-loupe" not in client.get("/?q=absent").text
    assert "<fk-loupe" not in client.get("/?want=1").text


def test_preview_keeps_unknown_delivery_and_the_marketplace_exclusions(env):
    db, client = env
    db.run("UPDATE listings SET ship=NULL WHERE item_id='111'")
    page = client.get("/?show=all&view=cards").text
    preview = page.split("<fk-loupe", 1)[1].split("</fk-loupe>", 1)[0]
    assert "Delivery unknown" in preview and "With delivery" not in preview
    db.run("UPDATE listings SET item_id='ct111' WHERE item_id='111'")
    assert "<fk-loupe" not in client.get("/?show=all&view=cards").text


def test_preview_matches_first_twelve_table_rows_across_groups_and_pages(env, monkeypatch):
    db, client = env
    monkeypatch.setattr(api, "LISTING_LIMIT", 13)
    # Today's 111 leads even though every older deal is cheaper.
    for item in range(215, 200, -1):
        db.run(
            """INSERT INTO listings (item_id, kind, want_id, title, usd, star, deal,
                                     first_seen, last_seen)
               VALUES (?, 'psa', 1, 'Vegito', ?, '2', 1, '2020-01-01', '2020-01-02')""",
            str(item),
            item,
        )
    for number, count in [(1, 14), (2, 2)]:
        page = client.get(f"/?show=deals&sort=price&group=rating&page={number}").text
        assert 'href="/design/loupe.css?v=' in page and 'src="/design/loupe.js?v=' in page
        assert "results" in page.split('data-live="', 1)[1].split('"', 1)[0].split()
        assert page.index('name="q"') < page.index('id="results"') < page.index("<fk-loupe")
        results = page.split('id="results"', 1)[1]
        preview = re.findall(r'<h2><a href="(/deal/[^"]+)"', results)
        rows = re.findall(r'<a href="(/deal/[^"]+)"><b>', results)
        assert len(rows) == count and preview == rows[:12]
        if number == 1:
            assert preview[0] == "/deal/111/psa"
        else:
            assert "/deal/111/psa" not in preview


@pytest.mark.parametrize("verdict", ["unclear", "differs"])
def test_preview_labels_raw_auction_risk_and_art(env, verdict):
    db, client = env
    db.save_want({**db.want(1), "raw_caution": "Proxies are sold."}, 1)
    db.run(
        """UPDATE listings SET kind='raw', auction=1, time_left='2h 15m',
           art=json_object('verdict', ?) WHERE item_id='111'""",
        verdict,
    )
    page = client.get("/?show=all").text
    preview = page.split("<fk-loupe", 1)[1].split("</fk-loupe>", 1)[0]
    assert "Auction" in preview and "2h 15m" in preview
    assert "Fake risk" in preview and f"Art {verdict}" in preview
