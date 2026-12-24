"""What the catalogue refuses: input nobody typed on the page, an answer it cannot trust, and a
choice that has gone. Nothing may be added, and no paid lookup spent."""

import pytest
from sleeper import catalogue, pokemon_sources
from test_catalogue import (  # noqa: F401  pylint: disable=unused-import
    choose,
    fixture_env,
    token,
)


@pytest.mark.parametrize(
    "path,status",
    [
        ("/catalogue?start=-1", 400),
        ("/catalogue?start=10001", 400),
        ("/catalogue?source=nonsense", 400),
        ("/catalogue?name=" + "x" * 101, 502),
        ("/catalogue/art/none/0", 404),
        ("/catalogue/print/none/0", 409),
    ],
)
def test_addresses_no_page_offers(env, path, status):
    db, client, calls = env
    assert client.get(path).status_code == status
    assert not calls and not db.wants()


def test_a_print_needs_a_known_action_and_grade_and_a_live_token(env):
    db, client, _ = env
    key = token(choose(client, "name=Fish"))
    for data in ({"action": "sell"}, {"action": "own", "grade": "PSA 11"}, {"action": "own"}):
        assert client.post("/catalogue/add", data={"token": key} | data).status_code == 400
    assert client.post("/catalogue/add", data={"token": "x", "action": "want"}).status_code == 409
    assert not db.wants()
    done = client.post("/catalogue/add", data={"token": key, "action": "own", "grade": "PSA 9"})
    assert done.status_code == 200 and db.owned()[1]["grade"] == "PSA 9"
    again = client.post("/catalogue/add", data={"token": key, "action": "want"})
    assert again.status_code == 409 and len(db.wants()) == 1


def test_a_printing_the_source_cannot_confirm_is_not_offered(env, monkeypatch):
    db, client, _ = env

    def down(*_args, **_kwargs):
        raise OSError("unavailable")

    monkeypatch.setattr(catalogue, "details", down)
    page = choose(client, "name=Fish")
    assert page.status_code == 502 and "/catalogue/add" not in page.text and not db.wants()


SETS = [
    {"name": "Set One", "id": "sv2", "ptcgoCode": "PAL", "printedTotal": 193},
    {"name": "Set Two", "id": "sv3", "ptcgoCode": "TWO"},
]
CARDS = [
    {"name": "Fish", "number": "203", "images": {"large": "https://images.pokemontcg.io/a.png"}},
    {"name": "Fish", "number": "TG03", "images": {"large": "https://elsewhere.example/b.png"}},
    {"name": "Bird", "number": "203"},
]


def data_source(monkeypatch, sets):
    monkeypatch.setattr(
        catalogue, "fetch", lambda _db, url: sets if url.endswith("/sets/en.json") else CARDS
    )


@pytest.mark.parametrize(
    "number,found",
    [
        ("", ["203/193", "TG03"]),
        ("203", ["203/193"]),
        ("0203/193", ["203/193"]),
        ("203/194", []),  # another set's card with the same number
        ("TG03/30", []),  # a printed total that the card does not carry
    ],
)
def test_the_english_data_matches_a_number_with_its_total(monkeypatch, number, found):
    data_source(monkeypatch, SETS)
    rows = pokemon_sources.dataset(None, "fish", "pal", number)
    assert [r["no"] for r in rows] == found
    assert all(r["finish"] == "" for r in rows)  # this source never vouches for a finish
    assert all(not r["art"] for r in rows if r["no"] == "TG03")  # not a picture host we know


def test_the_english_data_never_guesses_between_sets(monkeypatch):
    data_source(monkeypatch, SETS)
    assert pokemon_sources.dataset(None, "Fish", "Unknown", "") == []
    for sets in (SETS + [SETS[0] | {"id": "sv9"}], [SETS[0] | {"id": "../secrets"}]):
        data_source(monkeypatch, sets)
        with pytest.raises(ValueError):
            pokemon_sources.dataset(None, "Fish", "PAL", "")


def test_a_wallet_card_with_a_missing_part_is_left_out():
    info = {
        "clean_name": "Fish",
        "product_type": "card",
        "card_number": "203/193",
        "set_name": "SV02: Set One",
        "set_id": "51",
        "set_code": "PAL",
    }
    read = pokemon_sources.wallet_card({"id": "pk_x", "card_info": info}, {"51": "en"})
    assert (read["name"], read["set_name"], read["alias"]) == ("Fish", "Set One", "SV02")
    assert read["image_id"] == "" and read["tcgplayer"] is None and read["quotes"] == []
    for gone in ("clean_name", "card_number", "set_code"):
        assert not pokemon_sources.wallet_card({"card_info": info | {gone: None}}, {"51": "en"})
    assert not pokemon_sources.wallet_card(
        {"card_info": info | {"product_type": "sealed"}}, {"51": "en"}
    )
    assert not pokemon_sources.wallet_card({"card_info": info}, {"52": "ja"})  # language unknown


@pytest.mark.parametrize("key,ident", [("", "pk_" + 96 * "a"), ("k", "pk_../sets"), ("k", "")])
def test_artwork_is_asked_for_by_its_own_kind_of_name_only(key, ident):
    with pytest.raises(ValueError):
        pokemon_sources.artwork(None, key, ident)
