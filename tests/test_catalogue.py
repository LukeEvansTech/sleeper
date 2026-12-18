"""Search, preview and write through the real routes, with the card providers offline."""

import csv
import io
import json
import re

import pytest
from fastapi.testclient import TestClient
from fieldkit import images, net
from PIL import Image
from sleeper import catalogue, collectr, config, match, slab
from sleeper.db import DB
from sleeper.web import create_app


@pytest.fixture(name="env")
def fixture_env(monkeypatch, tmp_path):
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
    return db, TestClient(create_app(settings, db)), calls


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
    page = choose(client, query)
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
