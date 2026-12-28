"""Search, preview and write through the real routes, with the card providers offline."""

import csv
import io
import json
import re

import pytest
from fastapi.testclient import TestClient
from fieldkit import images, net
from PIL import Image
from sleeper import (
    catalogue,
    catalogue_quota,
    collectr,
    config,
    ebay_api,
    fresh,
    match,
    slab,
    wantform,
)
from sleeper.db import DB
from sleeper.web import buy_links, create_app


@pytest.fixture(name="env")
def fixture_env(monkeypatch, tmp_path):
    monkeypatch.delenv("SLEEPER_POKEWALLET_API_KEY", raising=False)
    monkeypatch.delenv("SLEEPER_JUSTTCG_API_KEY", raising=False)
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    settings = config.load()
    db = DB(settings.common.db_path)
    calls = []

    def request(method, url, **_kwargs):
        assert method == "GET"
        calls.append(url)
        if "detail_iframe" in url:
            raw = '<span class="rareData">SR★</span>'.encode()
        elif "/na/cardlist/" in url:
            raw = b'<a href="./detail_iframe.php?card_no=UE15BT/EVA-1-012_p1"><img class="lazy" data-src="/na/images/cardlist/card/UE15BT_EVA-1-012_p1.png?v3" alt="UE15BT/EVA-1-012_p1 Asuka"></a>'
        elif "scryfall" in url:
            raw = json.dumps(
                {
                    "data": [
                        {
                            "name": "Example",
                            "set": "fin",
                            "set_name": "Final Fantasy",
                            "collector_number": "567",
                            "finishes": ["foil"],
                            "promo_types": ["chocobotrackfoil"],
                            "tcgplayer_id": 5,
                            "card_faces": [
                                {"image_uris": {"large": "https://cards.scryfall.io/567.jpg"}}
                            ],
                        }
                    ]
                }
            ).encode()
        elif url.endswith("/sets"):
            raw = b'[{"id":"sv02","name":"Set One","cardCount":{"official":193}}]'
        elif "/cards?" in url:
            raw = b'[{"name":"Fish","id":"sv02-203","localId":"203","image":"https://assets.tcgdex.net/en/sv/sv02/203"}]'
        else:
            assert url.endswith("/sv02-203")
            raw = b'{"id":"sv02-203","variants":{"holo":true},"pricing":{"cardmarket":{"idProduct":55},"tcgplayer":{"holofoil":{"productId":12}}}}'
        return net.Response(200, {}, raw, len(raw), 1, 0)

    stream = io.BytesIO()
    Image.new("RGB", (12, 15)).save(stream, "PNG")
    monkeypatch.setattr(net, "request", request)
    monkeypatch.setattr(images, "fetch", lambda _: stream.getvalue())
    return db, TestClient(create_app(settings, db), base_url="http://localhost"), calls


def token(response):
    assert response.status_code == 200
    return re.search(r'name="token" value="([^"]+)"', response.text)[1]


def choose(client, query):
    response = client.get("/catalogue?" + query)
    assert response.status_code == 200
    return client.get(re.search('href="(/catalogue/print/[^"]+)"', response.text)[1])


def test_search_cached_add_paused_owned_and_no_duplicate(env):
    db, client, calls = env
    query = "name=Fish&no=203%2F193&code=sv02"
    results = client.get("/catalogue?" + query).text
    assert 'popovertarget="fk-zoom-printing-1"' in results
    assert results.index('class="zoom"') < results.index('href="/catalogue/print/')
    page = choose(client, query)
    assert 'id="fk-zoom-printing" popover' in page.text
    assert page.text.count('referrerpolicy="no-referrer"') >= 3
    assert "TCGplayer 12" in page.text and "Cardmarket 55" in page.text
    again = choose(client, query)
    assert len(calls) == 3 and not db.wants()
    data = {"token": token(page), "action": "own", "grade": "PSA 9"}
    assert client.post("/catalogue/add", data=data).status_code == 200
    assert db.owned()[1]["grade"] == "PSA 9"
    assert not db.want(1)["_enabled"]
    assert client.get("/refs/" + db.want(1)["refs"][0]).status_code == 200
    assert client.post("/catalogue/add", data=data).status_code == 409
    assert client.post("/catalogue/add", data=data | {"token": token(again)}).status_code == 409
    assert "Already in Sleeper" in choose(client, query).text
    assert len(db.wants()) == 1


def test_union_arena_parallel_to_grading(env):
    db, client, _ = env
    page = choose(client, "game=ua&name=Asuka&no=EVA-1-012_p1")
    result = client.post("/catalogue/add", data={"action": "submit", "token": token(page)})
    assert result.status_code == 200
    assert db.want(1)["cards"] == "UE15BT/EVA-1-012_p1 SR★"
    assert not db.want(1)["_enabled"] and not db.owned()
    assert db.one("SELECT state FROM grading_cards WHERE want_id=1")["state"] == "to submit"
    assert db.want(1)["refs"] == ["UE15BT_EVA-1-012_p1.jpg"]


def test_magic_add_and_existing_print(env):
    db, client, _ = env
    page = choose(client, "game=mtg&code=FIN&no=567")
    assert "Chocobo Track foil" in page.text
    assert (
        client.post("/catalogue/add", data={"token": token(page), "action": "want"}).status_code
        == 200
    )
    w = db.want(1)
    assert w["_enabled"] and w["tcgplayer"] == 5
    assert not w.get("foil") and not match.tcg_product(w)
    assert match.keep(w, "psa", "Example 567 PSA 10", "")
    assert not match.keep(w, "psa", "Example 1567 PSA 10", "")
    assert "Already in Sleeper" in choose(client, "game=mtg&name=Example").text


def magic_print(**changes):
    return {
        "name": "Cabal Coffers",
        "flavor_name": "Minas Morgul",
        "set": "ltc",
        "set_name": "Tales of Middle-earth Commander",
        "collector_number": "390",
        "promo_types": ["surgefoil"],
        "finishes": ["foil"],
    } | changes


def test_magic_same_name_keeps_the_single_name_search(env, monkeypatch):
    db, _, _ = env
    card = magic_print(flavor_name="CABAL COFFERS")
    monkeypatch.setattr(catalogue, "fetch", lambda *_: {"data": [card]})
    w = catalogue.spec(catalogue.magic(db, "", "LTC", "390")[0])
    assert w["who"] == "Cabal Coffers LTC #390 Surge foil"
    assert w["q"] == "Cabal Coffers 390 psa 10" and "magic_names" not in w


def test_magic_alias_on_search_detail_and_want(env, monkeypatch):
    db, client, _ = env
    monkeypatch.setattr(catalogue, "fetch", lambda *_: {"data": [magic_print()]})
    query = "game=mtg&code=LTC&no=390"
    label = "Minas Morgul (Cabal Coffers)"
    assert label in client.get("/catalogue?" + query).text
    page = choose(client, query)
    assert label in page.text
    response = client.post("/catalogue/add", data={"token": token(page), "action": "want"})
    assert response.status_code == 200
    w = db.want(1)
    assert w["who"] == label + " LTC #390 Surge foil"
    assert w["catalogue"] == "mtg|en|ltc|390"
    assert "Already in Sleeper" in choose(client, query).text
    assert match.searches(w) == [("psa", '("Minas Morgul","Cabal Coffers") 390 psa 10')]
    assert "Minas+Morgul+390" in buy_links(w)[2][1]
    assert wantform.set_raw(db, 1, True) == "saved"
    w = db.want(1)
    searches = dict(match.searches(w))
    assert ebay_api.split_query(searches["raw"]) == (
        '("Minas Morgul","Cabal Coffers") 390',
        ["psa", "bgs", "cgc", "tag", "graded"],
    )
    for kind, query in searches.items():
        grade = " PSA 10" if kind == "psa" else ""
        for name in ["Minas Morgul", "Cabal Coffers", label]:
            title = f"{name} #0390 Surge Foil{grade}"
            assert fresh.names(query, title) and match.keep(w, kind, title, "")
        assert match.keep(w, kind, "Minas Morgul LTC0390" + grade, "")
        assert match.keep(w, kind, "Cabal Coffers LTC #390" + grade, "")
        assert match.keep(w, kind, "Cabal Coffers LTR LTC #390" + grade, "")
        assert match.keep(
            w, kind, "Cabal Coffers #390 Tales of Middle-earth Commander LTR" + grade, ""
        )
        for wrong in [
            "Minas Morgul, Dark Fortress #558",
            "Cabal Coffers LTR390",
            "Cabal Coffers LTR #390",
            "Cabal Coffers LTR 0390",
            "Cabal Coffers #390 LTR",
            "Cabal Coffers LTR Surge Foil (390)",
            "Cabal Coffers LTR No. 390",
            "Minas Morgul #390 no foil",
            "Cabal Coffers #390 not foil",
            "Minas Morgul #390z",
            "Cabal Coffers #1390",
            "Cabal Coffers 123/390",
            "Cabal Coffers #390 Non-Foil",
            "Cabal Ritual #390",
            "Minas Morgulshire #390",
        ]:
            assert not match.keep(w, kind, wrong + grade, "")


def test_magic_face_alias_quotes_and_foil(env, monkeypatch):
    db, _, _ = env
    card = magic_print(
        name="Lightning Bolt",
        flavor_name=None,
        card_faces=[{"flavor_name": "Vivi's Thunder Magic"}],
        set="sld",
        collector_number="1871",
        promo_types=[],
        finishes=["foil", "nonfoil"],
    )
    monkeypatch.setattr(catalogue, "fetch", lambda *_: {"data": [card]})
    w = catalogue.spec(catalogue.magic(db, "", "SLD", "1871")[0])
    assert w["who"] == "Vivi's Thunder Magic (Lightning Bolt) SLD #1871 Foil"
    assert w["foil"]
    for name in ("Vivi’s Thunder Magic", "Vivis Thunder Magic", "Lightning Bolt"):
        t = name + " 1871"
        assert fresh.names(w["q"], t + " PSA 10")
        assert match.keep(w, "psa", t + " PSA 10", "")
        assert not match.keep(w, "psa", t + " regular PSA 10", "")
        assert match.keep(w, "raw", t + " Foil", "")
        assert not match.keep(w, "raw", t, "")


def test_magic_grade_is_not_a_number_and_nonfoil_stays_separate(env, monkeypatch):
    db, _, _ = env
    card = magic_print(collector_number="10", finishes=["nonfoil"], promo_types=[])
    monkeypatch.setattr(catalogue, "fetch", lambda *_: {"data": [card]})
    w = catalogue.spec(catalogue.magic(db, "", "LTC", "10")[0])
    assert not match.keep(w, "psa", "Minas Morgul PSA GEM MT 10", "")
    for suffix in ["GEM MINT 10", "Pop 10", "GEM 10", "Population: 10"]:
        assert not match.keep(w, "psa", "Minas Morgul PSA 10 " + suffix, "")
        assert match.keep(w, "psa", "Minas Morgul #10 PSA 10 " + suffix, "")
    for label in ["Non-Foil", "Not Foil", "No foil"]:
        assert match.keep(w, "psa", f"Cabal Coffers #0010 {label} PSA 10", "")
    assert not match.keep(w, "psa", "Minas Morgul #10 Foil PSA 10", "")


def catalogue_want(game, name, no, **more):
    row = {"game": game, "name": name, "no": no, "code": "", "finish": "", "lang": "en"}
    return catalogue.spec(row | {"set_name": "Base Set"} | more)


def test_a_grade_a_pop_count_or_an_edition_is_not_a_card_number():
    mewtwo = catalogue_want("pokemon", "Mewtwo", "10/102")
    cloud = catalogue_want("mtg", "Cloud, Planet's Champion", "10", code="FIN")
    venusaur = catalogue_want("pokemon", "Venusaur", "3/102")
    alakazam = catalogue_want("pokemon", "Alakazam", "1/102")
    for w, wrong in (
        (mewtwo, "Mewtwo EX 158/162 BREAKthrough PSA GEM MT 10"),
        (mewtwo, "Mewtwo EX 158/162 PSA-10"),
        (mewtwo, "Mewtwo EX 158/162 PSA 10 GEM MINT 10"),
        (mewtwo, "Mewtwo 10th Anniversary 158/162 PSA 10"),
        (cloud, "Cloud, Planet's Champion FIN 482 PSA GEM MT 10"),
        (venusaur, "Venusaur PSA 10 Pop 3"),
        (venusaur, "Venusaur 15/102 PSA 10 Population: 3"),
        (alakazam, "Alakazam 1st Edition Fossil PSA 10"),
    ):
        assert match.why_dropped(w, "psa", wrong, "") == "id", wrong
    for w, right in (
        (mewtwo, "Mewtwo 10/102 PSA GEM MT 10"),
        (mewtwo, "PSA 10 Mewtwo #010 Base Set Pop 10"),
        (mewtwo, "Mewtwo 10 Base Set Holo PSA-10"),
        (cloud, "Cloud Planet's Champion FIN #10 PSA GEM MT 10"),
        (cloud, "Cloud FIN0010 PSA 10"),
        (venusaur, "Venusaur 3/102 PSA 10 Pop 3"),
        (alakazam, "Alakazam 1/102 1st Edition PSA 10"),
    ):
        assert match.why_dropped(w, "psa", right, "") is None, right


def test_a_stored_catalogue_want_is_not_matched_on_a_grade_either():
    w = catalogue_want("pokemon", "Mewtwo", "10/102")
    w["id"] = r"(?<!psa )(?<!psa)(?<!\d)0*10(?!\d)"  # as wants were given it until 2026-12-28
    assert not match.keep(w, "psa", "Mewtwo EX 158/162 PSA GEM MT 10", "")
    assert match.keep(w, "psa", "Mewtwo 10/102 PSA GEM MT 10", "")
    # A pattern written by hand is tried against the whole title, as it was.
    own = {"who": "Mewtwo", "q": "mewtwo psa 10", "id": "gem mt 10"}
    assert match.keep(own, "psa", "Mewtwo 10/102 PSA GEM MT 10", "")


def test_magic_alias_spelling_and_front_face(env, monkeypatch):
    db, _, _ = env
    card = magic_print(
        name="Fire and Ice // Water",
        flavor_name="Éowyn, Shieldmaiden",
        finishes=["etched"],
        promo_types=[],
    )
    monkeypatch.setattr(catalogue, "fetch", lambda *_: {"data": [card]})
    w = catalogue.spec(catalogue.magic(db, "", "LTC", "390")[0])
    assert w["who"] == "Éowyn, Shieldmaiden (Fire and Ice // Water) LTC #390 Etched"
    for name in ["Éowyn, Shieldmaiden", "Eowyn", "Fire & Ice", "Fire and Ice"]:
        title = name + " 390 PSA 10"
        assert fresh.names(w["q"], title) and match.keep(w, "psa", title, "")
    assert not match.keep(w, "psa", "Water #390 PSA 10", "")
    assert not match.keep(w, "psa", "Eowyn #390 Nonfoil PSA 10", "")
    for name in ["Fire and Ice", "Fire and Ice // Water"]:
        assert collectr.candidates(
            {"game": "mtg", "name": name, "code": "LTC", "no": "390"}, [w]
        ) == [w]


def test_magic_conflicting_sets_prefer_the_more_specific_name():
    w = {"catalogue": "mtg|en|mh2|42", "magic_set": "Modern Horizons 2", "magic_names": ["A", "B"]}
    title = "Modern Horizons 2 #42"
    assert not match.other_magic_set(w, title, ["Modern Horizons"])
    older = w | {"catalogue": "mtg|en|mh1|42", "magic_set": "Modern Horizons"}
    assert match.other_magic_set(older, title, ["Modern Horizons 2"])


def test_magic_wanted_set_code_that_is_a_word_needs_capitals():
    w = {"catalogue": "mtg|en|one|42", "magic_set": "Phyrexia: All Will Be One", "nostar": True}
    w |= {"magic_names": ["Terra", "Other"], "q": "terra", "id": r"\b42\b"}
    assert match.other_magic_set(w, "Terra #42 MH2 one of a kind", ["MH2"]) == "MH2"
    assert not match.other_magic_set(w, "Terra #42 ONE MH2", ["MH2"])
    assert match.keep(w, "psa", "Terra ONE #42 not FIN PSA 10 Gem Mint 10", "")
    assert match.keep(w, "psa", "terra one #42 fin psa 10", "")
    assert not match.keep(w, "psa", "Terra #42 FIN one of a kind PSA 10", "")


def test_magic_internal_apostrophe():
    w = catalogue.magic_search(["Y'shtola, Night's Blessed", "Lightning Bolt"], "42", "FCA")
    assert w["q"] == """("Y'shtola","Yshtola","Lightning Bolt") 42 psa 10"""
    for name in ["Y'shtola", "Y’shtola", "Yshtola", "Lightning Bolt"]:
        title = name + " #42 PSA 10"
        assert fresh.names(w["q"], title) and match.keep(w, "psa", title, "")


def test_magic_long_search_keeps_apostrophes_and_hyphens():
    names = ["Y'shtola " + "very long " * 5 + "name", "Spider-Man"]
    w = catalogue.magic_search(names, "42", "SLD")
    assert len(w["q"]) <= ebay_api.Q_MAX
    for name in [names[0], names[0].replace("'", ""), "Spider-Man", "Spider Man", "Spiderman"]:
        title = name + " 42 PSA 10"
        assert fresh.names(w["q"], title) and match.keep(w, "psa", title, "")


def test_magic_search_keeps_both_names_within_browse_limit():
    names = ["First " + "very long " * 6 + "legend", "Second " + "other " * 9 + "hero"]
    w = catalogue.magic_search(names, "42", "LTC")
    assert len(w["q"]) <= ebay_api.Q_MAX
    for name in names:
        title = f"{name} #0042 PSA 10"
        assert fresh.names(w["q"], title) and match.keep(w, "psa", title, "")
    assert not match.keep(w, "psa", "Other legend #42 PSA 10", "")


def test_source_failure_no_bad_reference(env, monkeypatch):
    db, client, _ = env
    page = choose(client, "name=Fish")
    monkeypatch.setattr(images, "fetch", lambda _: b"error")
    assert (
        client.post("/catalogue/add", data={"token": token(page), "action": "want"}).status_code
        == 502
    )
    assert not db.wants()
    assert not catalogue.safe_image("https://assets.tcgdex.net.evil.invalid/fish.png")
    assert not catalogue.safe_image("http://127.0.0.1/")
    assert client.get("/catalogue/print/no-such-search/0").status_code == 409
    assert "No matching" in client.get("/catalogue?name=Fish&no=203%2F194").text


def sample(**edits):
    return {
        "Category": "Pokemon",
        "Product Name": "Fish",
        "Set": "Set One",
        "Card Number": "203/193",
        "Watchlist": "false",
        "Variance": "Holofoil",
        "Grade": "PSA 10.0 GEM",
        "Quantity": "1",
        "Market Price (As of 2025-01-10)": "1,234.56",
    } | edits


def preview(client, *rows):
    content = io.StringIO()
    writer = csv.DictWriter(content, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return client.post(
        "/collectr/preview", files={"file": ("sample.csv", content.getvalue().encode("utf-8-sig"))}
    )


def confirm(client, key, *indices):
    return client.post("/collectr/apply", data={"selected": list(indices), "token": key})


def test_import_new_then_replay_is_safe(env):
    db, client, _ = env
    page = preview(client, sample(), sample(Watchlist="true"))
    assert "1 new" in page.text and "1 skipped" in page.text and not db.wants()
    assert confirm(client, token(page), 1).status_code == 400
    assert confirm(client, token(page), 0, 0).status_code == 400
    assert confirm(client, token(page), 0).status_code == 200
    assert confirm(client, token(page), 0).status_code == 409
    assert db.owned()[1]["market_usd"] == 1234.56 and db.want(1)["refs"]
    assert "1 current" in preview(client, sample()).text
    assert len(db.owned()) == 1


def test_market_only_preserves_purchase_and_rechecks_preview(env):
    db, client, _ = env
    wid = db.save_want(
        {"set": "PKM", "who": "Fish 203/193 · Set One", "pokemon_finish": "Holofoil"}
    )
    db.mark_owned(wid, "PSA 10")
    db.run("UPDATE owned SET paid_currency='GBP',paid_minor=5000")
    page = preview(client, sample())
    assert "1 newer prices" in page.text and not db.owned()[wid]["market_usd"]
    db.set_market(wid, 999, "2025-01-01")
    assert confirm(client, token(page), 0).status_code == 409
    assert confirm(client, token(preview(client, sample())), 0).status_code == 200
    assert db.owned()[wid]["paid_minor"] == 5000
    assert db.owned()[wid]["market_on"] == "2025-01-10"
    db.set_market(wid, 300, "2025-02-10")
    assert "1 current" in preview(client, sample()).text


def test_old_export_cannot_reclaim_anothers_card_or_replace_a_second_copy(env):
    db, client, _ = env
    db.save_want({"set": "PKM", "who": "Fish 203/193 · Set One", "pokemon_finish": "Holofoil"})
    db.run(
        "INSERT INTO grading_cards(owner,line,name,number) VALUES ('other','Fish','Fish Rare','203')"
    )
    db.save_want({"set": "PKM", "who": "Bird 094/088 · Set Two"})
    db.mark_owned(2, "PSA 10 x2")
    page = preview(
        client,
        sample(),
        sample(**{"Product Name": "Bird", "Set": "Set Two", "Card Number": "094/088"}),
    )
    assert "Another owner" in page.text and "Keep PSA 10 x2" in page.text
    assert confirm(client, token(page), 0, 1).status_code == 400
    assert db.owned()[2]["grade"] == "PSA 10 x2" and db.want(1)["_enabled"]


def test_conflicts_and_unrecognised_files(env):
    db, client, _ = env
    assert "2 to review" in preview(client, sample(), sample()).text
    for row in [
        sample(Grade=""),
        sample(Quantity="-1"),
        sample(**{"Market Price (As of 2025-01-10)": "NaN"}),
        sample(Watchlist=""),
    ]:
        assert "1 to review" in preview(client, row).text
    assert (
        client.post("/collectr/preview", files={"file": ("test.csv", b"random\n1")}).status_code
        == 400
    )
    with pytest.raises(ValueError):
        collectr.parse(b"x" * (collectr.MAX_BYTES + 1))
    assert not db.wants()


def magic_row(**edits):
    return sample(
        **{
            "Product Name": "Example (Chocobo Track Foil)",
            "Set": "Universes Beyond: FINAL FANTASY",
            "Category": "Magic: The Gathering",
            "Card Number": "0567",
            "Variance": "Foil",
        }
        | edits
    )


def test_magic_import_checks_finish_number_and_name(env, monkeypatch):
    db, client, _ = env
    monkeypatch.setattr(catalogue.printings, "PAUSE", 0)
    page = preview(client, magic_row())
    assert confirm(client, token(page), 0).status_code == 200
    assert db.want(1)["who"] == "Example FIN #567 Chocobo Track foil"
    assert "1 current" in preview(client, magic_row()).text
    for row in [
        magic_row(Variance="Normal"),
        magic_row(**{"Product Name": "Wrong name"}),
        sample(Variance="1st Edition Holofoil"),
        sample(**{"Product Name": "Fish (JP)"}),
    ]:
        assert "1 to review" in preview(client, row).text
    assert len(db.owned()) == 1


@pytest.mark.parametrize("name", ["Minas Morgul", "Cabal Coffers"])
def test_magic_import_either_name_then_replay(env, monkeypatch, name):
    db, client, _ = env
    monkeypatch.setattr(catalogue, "fetch", lambda *_: {"data": [magic_print()]})

    def csv_row(product):
        return magic_row(
            **{
                "Set": "Commander: The Lord of the Rings: Tales of Middle-earth",
                "Product Name": product + " (Surge Foil)",
                "Card Number": "0390",
            }
        )

    page = preview(client, csv_row(name))
    assert confirm(client, token(page), 0).status_code == 200
    assert db.want(1)["who"] == "Minas Morgul (Cabal Coffers) LTC #390 Surge foil"
    for product in ("Minas Morgul", "Cabal Coffers"):
        assert "1 current" in preview(client, csv_row(product)).text
    assert "1 to review" in preview(client, csv_row("Minas Morgul, Dark Fortress")).text
    assert len(db.owned()) == 1


def test_no_partial_apply_or_forged_selection(env):
    db, client, _ = env
    rows = preview(client, sample(), sample(**{"Product Name": "Other", "Card Number": "42/193"}))
    assert confirm(client, token(rows), -1).status_code == 400
    assert confirm(client, token(rows), 0, 1).status_code == 400
    assert not db.wants() and not db.owned()
    assert confirm(client, token(rows), 0).status_code == 200
    assert len(db.owned()) == 1


def test_existing_want_requires_confirmation_and_import_expires(env):
    db, client, calls = env
    db.save_want({"set": "PKM", "who": "Fish 203/193 · Set One", "pokemon_finish": "Holofoil"})
    db.run("UPDATE wants SET updated='2024-01-01'")
    page = preview(client, sample())
    assert "1 wanted" in page.text and not re.search(r'name="selected"[^>]* checked', page.text)
    assert db.want(1)["_enabled"] and not db.owned()
    db.run("UPDATE catalogue_cache SET expires=0")
    assert confirm(client, token(page), 0).status_code == 409
    assert confirm(client, token(preview(client, sample())), 0).status_code == 200
    assert not db.want(1)["_enabled"] and db.owned()[1]["grade"] == "PSA 10"
    assert not calls


def test_refusal_pauses_scryfall_without_blocking_other_sources(env, monkeypatch):
    db, client, calls = env
    monkeypatch.setattr(catalogue.printings, "PAUSE", 0)

    def refused(*_args, **_kwargs):
        calls.append("refusal")
        return net.Response(429, {}, b"", 0, 1, 0)

    monkeypatch.setattr(net, "request", refused)
    assert client.get("/catalogue?game=mtg&code=FIN").status_code == 502
    assert client.get("/catalogue?game=mtg&code=FIC").status_code == 502
    assert calls == ["refusal"] and db.get(catalogue.printings.REFUSED, 0)


def test_pokemon_price_needs_a_confirmed_matching_finish(env):
    db, client, _ = env
    w = {"set": "PKM", "who": "Fish 203/193 · Set One", "q": "Fish 203 psa 10"}
    db.save_want(w)
    db.mark_owned(1, "PSA 10")
    db.set_market(1, 25, "2024-12-01")
    for variance in ("Holofoil", "Reverse Holofoil", "Normal", ""):
        page = preview(client, sample(Variance=variance))
        assert "1 to review" in page.text and 'name="selected"' not in page.text
        assert confirm(client, token(page), 0).status_code == 400
    assert 'name="pokemon_finish"' in client.get("/wants/1").text
    response = client.post("/wants", data=w | {"_id": "1", "pokemon_finish": "Normal"})
    assert response.status_code == 200 and db.want(1)["pokemon_finish"] == "Normal"
    for variance in ("Reverse Holofoil", "Holofoil"):
        page = preview(client, sample(Variance=variance))
        assert "Sleeper has Normal" in page.text and 'name="selected"' not in page.text
        assert confirm(client, token(page), 0).status_code == 400
    assert db.owned()[1]["market_usd"] == 25
    assert re.search(
        r'name="selected"[^>]* checked', preview(client, sample(Variance="Normal")).text
    )


def test_import_checks_provider_finish_and_remembers_it(env):
    db, client, _ = env
    page = preview(client, sample(Variance="Normal"))
    assert confirm(client, token(page), 0).status_code == 400 and not db.wants()
    assert confirm(client, token(preview(client, sample())), 0).status_code == 200
    assert db.want(1)["pokemon_finish"] == "Holofoil"
    db.set_market(1, 25, "2024-12-01")
    assert "1 to review" in preview(client, sample(Variance="Reverse Holofoil")).text
    assert "1 newer prices" in preview(client, sample()).text


def test_catalogue_arena_want_checks_print_outside_original_sets():
    w = catalogue.spec(
        {
            "game": "ua",
            "set_name": "BLC",
            "name": "Ichigo Kurosaki",
            "no": "BLC-1-041_p1",
            "code": "UE01BT",
            "rarity": "SR★",
            "finish": "Parallel",
        }
    )
    assert match.searches(w)

    def keep(printed):
        return match.keep(w, "psa", f"Ichigo Kurosaki {printed} PSA 10", "")

    assert keep("BLC-1-041 SR★")
    assert keep("BLC-1-041_p1 SR 1 Star")
    for wrong in ["BLC-1-040 SR", "BLC-1-041 SR★★", "#040 SR★", "BLC-1-041_p2", "BLC-2-041 SR★"]:
        assert not keep(wrong)


def test_indonesian_catalogue_title_slab_and_raw_card_language(env):
    db, client, _ = env
    page = choose(client, "lang=id&name=Fish")
    assert (
        client.post("/catalogue/add", data={"action": "want", "token": token(page)}).status_code
        == 200
    )
    w = db.want(1)
    assert w["lang"] == "indonesian" and "indonesian" in w["q"]
    title = "Fish 203 Indonesian PSA 10"
    assert match.keep(w, "psa", title, "Located in Indonesia")
    assert not match.keep(w | {"lang": ""}, "psa", title, "")
    assert not match.keep(w, "psa", "Fish 203 English PSA 10", "")
    label = slab.parse({"lang": "INDONESIAN", "grader": "PSA", "grade": "10", "sure": True})
    assert slab.wrong(label, w) == "" and slab.wrong(label) == "slab says Indonesian"
    assert slab.wrong(label | {"lang": "JAPANESE"}, w) == "slab says Japanese"
    raw = {"card_lang": "INDONESIAN", "sure": True}
    assert slab.card_wrong(raw, w["lang"]) == "" and slab.card_wrong(raw) == "card is Indonesian"


@pytest.fixture(name="extra")
def fixture_extra(env, monkeypatch):
    db, _, _ = env
    monkeypatch.setenv("SLEEPER_POKEWALLET_API_KEY", "test-credential")
    settings = config.load()
    assert "test-credential" not in repr(settings)
    card = {
        "id": "pk_" + 96 * "a",
        "card_info": {
            "clean_name": "Fish",
            "product_type": "card",
            "card_number": "203/193",
            "set_name": "SV02: Set One",
            "set_id": "51",
            "set_code": "PAL",
            "variants": ["Holofoil"],
        },
        "images": {"languages": ["en"]},
        "tcgplayer": {
            "url": "https://www.tcgplayer.com/product/12",
            "prices": [{"sub_type_name": "Holofoil", "market_price": 2.15}],
        },
    }
    payload = {"results": [card], "pagination": {"total_pages": 1}}
    sets = [{"set_id": "51", "language": "eng"}, {"set_id": "52", "language": "jap"}]
    original = net.request
    calls = []

    def request(method, url, **kwargs):
        assert "test-credential" not in url
        if not url.startswith("https://api.pokewallet.io/"):
            assert "X-API-Key" not in kwargs["headers"]
            if "sets/en.json" in url:
                data = [{"name": "Set One", "id": "sv2", "ptcgoCode": "PAL", "printedTotal": 193}]
            elif "cards/en/sv2.json" in url:
                data = [
                    {
                        "name": "Fish",
                        "number": "203",
                        "images": {"large": "https://images.pokemontcg.io/sv2/203_hires.png"},
                    }
                ]
            else:
                return original(method, url, **kwargs)
        else:
            calls.append(url)
            assert kwargs["headers"]["X-API-Key"] == "test-credential" and kwargs["redirects"] == 0
            if "images/" in url:
                raw = images.fetch("fixture")
                return net.Response(200, {}, raw, len(raw), 1, 0)
            if "blocked" in url:
                return net.Response(429, {}, b"", 0, 1, 0)
            data = {"data": sets} if url.endswith("/sets") else payload
        raw = json.dumps(data).encode()
        return net.Response(200, {}, raw, len(raw), 1, 0)

    monkeypatch.setattr(net, "request", request)
    return db, TestClient(create_app(settings, db), base_url="http://localhost"), calls, payload


def test_wallet_selection_art_and_same_print_across_sources(extra):
    db, client, calls, _ = extra
    query = "name=Fish&no=203%2F193&code=PAL"
    page = choose(client, query)
    assert "PokeWallet" in page.text and "TCGplayer 12" in page.text and "$2.15" in page.text
    assert "test-credential" not in page.text and "api.pokewallet.io" not in page.text
    assert len(calls) == 2
    src = re.search('src="(/catalogue/art/[^"]+)"', page.text)[1]
    assert client.get(src).headers["content-type"] == "image/jpeg"
    assert client.get(src + "/bad").status_code == 404
    assert client.get("/catalogue/art/invented/0").status_code == 404
    assert (
        client.post("/catalogue/add", data={"action": "want", "token": token(page)}).status_code
        == 200
    )
    assert db.want(1)["refs"] and db.want(1)["tcgplayer"] == 12
    assert "Already in Sleeper" in choose(client, query + "&source=wallet").text
    assert "Already in Sleeper" in choose(client, "name=Fish&source=tcgdex").text
    data_page = choose(client, query + "&source=data")
    assert "Already in Sleeper" in data_page.text and "Finish unverified" in data_page.text
    assert len(calls) == 3
    assert (
        db.one("SELECT COUNT(*) AS n FROM catalogue_cache WHERE body LIKE '%test-credential%'")["n"]
        == 0
    )


def test_wallet_disabled_and_dataset_set_required(env):
    _, client, calls = env
    assert "PokeWallet" not in client.get("/catalogue").text
    assert client.get("/catalogue?source=wallet&name=Fish").status_code == 400
    assert client.get("/catalogue?source=data&name=Fish").status_code == 400
    assert client.get("/catalogue?source=data&code=PAL&lang=ja").status_code == 400
    assert not calls


def test_wallet_refusal_does_not_block_primary(extra):
    _, client, calls, _ = extra
    assert "TCGdex" in choose(client, "name=Fish").text and not calls
    blocked = client.get("/catalogue?source=wallet&name=blocked")
    assert blocked.status_code == 429 and int(blocked.headers["Retry-After"]) > 3500
    assert "Try again at" in blocked.text
    assert client.get("/catalogue?source=wallet&name=Fish").status_code == 429
    assert "TCGdex" in choose(client, "name=Fish").text and len(calls) == 2


def test_wallet_language_comes_from_set(extra):
    db, client, _, data = extra
    data["results"][0]["card_info"]["set_id"] = "52"
    query = "source=wallet&name=Fish"
    assert "No matching" in client.get("/catalogue?" + query).text
    page = choose(client, query + "&lang=ja")
    assert (
        client.post("/catalogue/add", data={"token": token(page), "action": "want"}).status_code
        == 200
    )
    assert db.want(1)["lang"] == "japanese"


def test_collectr_missing_print_uses_wallet_only_on_confirmation(extra, monkeypatch):
    db, client, calls, _ = extra
    monkeypatch.setattr(catalogue, "pokemon", lambda *_: [])
    page = preview(client, sample())
    assert not calls
    assert confirm(client, token(page), 0).status_code == 200
    assert db.want(1)["pokemon_finish"] == "Holofoil" and db.want(1)["refs"]
    assert db.owned()[1]["market_usd"] == 1234.56
    assert "1 current" in preview(client, sample()).text


@pytest.mark.parametrize(
    "case", ["name", "total", "language", "finish", "partial", "ambiguous", "primary conflict"]
)
def test_collectr_never_guesses_from_wallet(extra, monkeypatch, case):
    db, client, calls, data = extra
    info = data["results"][0]["card_info"]
    if case != "primary conflict":
        monkeypatch.setattr(catalogue, "pokemon", lambda *_: [])
    if case == "name":
        info["clean_name"] = "Fish V"
    if case == "total":
        info["card_number"] = "203/194"
    if case == "language":
        info["set_id"] = "52"
    if case == "finish":
        info["variants"] = ["Normal"]
    if case == "partial":
        data["pagination"]["total_pages"] = 2
    if case == "ambiguous":
        data["results"] *= 2
    if case == "primary conflict":
        info["variants"] = ["Normal"]
    page = preview(client, sample(Variance="Normal" if case == "primary conflict" else "Holofoil"))
    assert confirm(client, token(page), 0).status_code == 400
    assert not db.wants() and not db.owned()
    if case == "primary conflict":
        assert not calls


def test_wallet_fallback_when_primary_down(extra, monkeypatch):
    _, client, calls, _ = extra

    def unavailable(*_):
        raise OSError("unavailable")

    monkeypatch.setattr(catalogue, "pokemon", unavailable)
    assert client.get("/catalogue?source=tcgdex&name=Fish").status_code == 502
    assert not calls
    assert "PokeWallet" in choose(client, "name=Fish&no=203").text


@pytest.mark.parametrize("status", [200, 429])
def test_justtcg_prices_only_by_request_and_for_this_product(env, monkeypatch, status):
    db, plain, _ = env
    assert "JustTCG" not in choose(plain, "name=Fish").text
    monkeypatch.setenv("SLEEPER_JUSTTCG_API_KEY", "quote-credential")
    settings = config.load()
    assert "quote-credential" not in repr(settings)
    client = TestClient(create_app(settings, db), base_url="http://localhost")
    calls = []
    current = {
        "printing": "Holofoil",
        "price": 3.45,
        "condition": "Near Mint",
        "priceStatus": "current",
    }

    def request(method, url, **kwargs):
        assert method == "GET" and url.startswith(
            "https://api.justtcg.com/v1/cards?tcgplayerId=12&"
        )
        assert "quote-credential" not in url and kwargs["redirects"] == 0
        assert kwargs["headers"]["X-API-Key"] == "quote-credential"
        calls.append(url)
        raw = json.dumps(
            {
                "data": [
                    {
                        "tcgplayerId": "12",
                        "variants": [
                            current,
                            current | {"condition": "Damaged", "price": 1.23},
                            current | {"priceStatus": "stale", "price": 1.23},
                        ],
                    },
                    {"tcgplayerId": "13", "variants": [current | {"price": 1.23}]},
                ]
            }
        ).encode()
        return net.Response(status, {}, raw, len(raw), 1, 0)

    monkeypatch.setattr(net, "request", request)
    page = choose(client, "name=Fish")
    assert "Check JustTCG" in page.text and not calls
    for _ in range(2):
        detail = client.get(page.url.path + "?compare=true")
        assert token(detail) and "quote-credential" not in detail.text
        assert "$1.23" not in detail.text
        assert ("$3.45" if status == 200 else "JustTCG is unavailable") in detail.text
    assert len(calls) == 1 and not db.owned() and not db.wants()


def test_wallet_paces_artwork_without_blocking_cached_prints(extra):
    db, client, calls, _ = extra
    page = choose(client, "source=wallet&name=Fish")
    art = re.search('src="(/catalogue/art/[^"]+)"', page.text)[1]
    assert "PokeWallet 14/16 ready" in client.get("/catalogue").text
    for _ in range(14):
        catalogue_quota.reserve(db, "pokewallet")
    assert client.get(art).status_code == 429
    assert "PokeWallet 0/16 ready" in client.get("/catalogue").text
    cached = choose(client, "source=wallet&name=Fish")
    assert "Try again at" in cached.text and "Add to Wanted" not in cached.text
    resp = client.post("/catalogue/add", data={"token": token(page), "action": "want"})
    assert resp.status_code == 429 and "Nothing was added" in resp.text
    assert len(calls) == 2 and not db.wants()
    assert "TCGdex" in choose(client, "name=Fish").text


def test_collectr_quota_block_keeps_selection_atomic(extra, monkeypatch):
    db, client, calls, _ = extra
    monkeypatch.setattr(catalogue, "pokemon", lambda *_: [])
    for _ in range(14):
        catalogue_quota.reserve(db, "pokewallet")
    page = preview(client, sample())
    assert not calls
    result = confirm(client, token(page), 0)
    assert result.status_code == 429 and "Nothing was applied" in result.text
    assert len(calls) == 2 and not db.wants() and not db.owned()


def test_justtcg_wait_does_not_prevent_catalogue_actions(env, monkeypatch):
    db, _, calls = env
    monkeypatch.setenv("SLEEPER_JUSTTCG_API_KEY", "quote-credential")
    client = TestClient(create_app(config.load(), db), base_url="http://localhost")
    page = choose(client, "name=Fish")
    assert "JustTCG 8/8 ready" in client.get("/catalogue").text
    for _ in range(8):
        catalogue_quota.reserve(db, "justtcg")
    detail = client.get(page.url.path + "?compare=true")
    assert "Try again at" in detail.text and "Add to Wanted" in detail.text
    assert not any("justtcg.com" in url for url in calls)
    assert (
        client.post("/catalogue/add", data={"action": "want", "token": token(detail)}).status_code
        == 200
    )
