"""A grading card gets its own picture from its printing, with no want needed."""

import asyncio
import json
import os
import time
import urllib.error

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from sleeper import __main__ as cli
from sleeper import config, grading, photos, printings
from sleeper.db import DB
from sleeper.web import create_app

TIDUS = "2025 Magic the Gathering Final Fantasy Commander 0213 Tidus, Yuna's Guardian Character Borderless-Surge Foil"
VENOM = "2025 Magic the Gathering Marvel's Spider-Man 0233 Eddie Brock/Venom, Lethal Protector Classic Comic Borderless-Foil"
WRONG = "2025 Magic the Gathering Final Fantasy 0353 the Masamune Woodblock Borderless-Foil"
GONE = "2025 Magic the Gathering Final Fantasy Through the Ages 0042 Cloud Strife"
POKE = "2025 Pokemon Japanese SV 001 Pikachu"
STAY = "2025 Magic the Gathering Final Fantasy Through the Ages 0031 Stay With Me Foil"
JPG = cv2.imencode(".jpg", np.full((70, 50, 3), 128, np.uint8))[1].tobytes()
API = "https://api.scryfall.com/cards/"
ART = "https://cards.example/large/"
CARDS = {
    "fic/213": {"name": "Tidus, Yuna's Guardian", "image_uris": {"large": ART + "tidus.jpg"}},
    "spm/233": {
        "name": "Eddie Brock // Venom, Lethal Protector",
        "card_faces": [{"image_uris": {"large": ART + "venom.jpg"}}, {}],
    },
    "fin/353": {"name": "Some Other Card", "image_uris": {"large": ART + "other.jpg"}},
    "fca/31": {
        "name": "Rhystic Study",
        "flavor_name": "Stay With Me",
        "image_uris": {"large": ART + "s.jpg"},
    },
}


@pytest.fixture(name="env")
def fixture_env(tmp_path, monkeypatch):
    for k in [k for k in os.environ if k.startswith("SLEEPER_")]:
        monkeypatch.delenv(k)
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    calls = []

    def fake(url):
        calls.append(url)
        if url.startswith(ART):
            return JPG
        key = url.removeprefix(API)
        if key not in CARDS:
            raise urllib.error.HTTPError(url, 404, "Not Found", None, None)
        return json.dumps(CARDS[key]).encode()

    monkeypatch.setattr(photos, "_get", fake)
    monkeypatch.setattr(printings, "PAUSE", 0)
    s = config.load()
    db = DB(s.common.db_path)
    return s, db, calls


def test_cards_are_looked_up_by_set_and_number_and_checked_by_name(env):
    s, db, calls = env
    grading.add_cards(db, "\n".join([TIDUS, VENOM, WRONG, GONE, POKE, STAY]), grading.ME, None)
    got = {c["number"]: name for c, name in grading.fetch_pictures(db, s.refs_dir, pause=0)}
    assert got == {
        "0213": "print-fic-213.jpg",
        "0233": "print-spm-233.jpg",
        "0353": "",
        "0042": "",
        "001": "",
        "0031": "print-fca-31.jpg",
    }
    assert (s.refs_dir / "print-spm-233.jpg").read_bytes() == JPG  # a two-faced card: its front
    assert not (s.refs_dir / "print-fin-353.jpg").exists()  # another card's name: not kept
    assert API + "fca/42" in calls and not any("pokemon" in c.lower() for c in calls)
    calls.clear()
    again = grading.fetch_pictures(db, s.refs_dir, pause=0)
    assert [c["number"] for c, _ in again] == [
        "0353",
        "0042",
        "001",
    ]  # kept ones are not asked again
    assert API + "fic/213" not in calls


def test_a_failed_call_is_that_cards_miss_not_the_end(env, monkeypatch):
    s, db, _calls = env
    grading.add_cards(db, f"{GONE}\n{TIDUS}", grading.ME, None)
    real = photos._get  # pylint: disable=protected-access

    def flaky(url):
        if "fca" in url:
            raise OSError("timed out")
        return real(url)

    monkeypatch.setattr(photos, "_get", flaky)
    got = [name for _, name in grading.fetch_pictures(db, s.refs_dir, pause=0)]
    assert got == ["", "print-fic-213.jpg"]


def test_the_page_shows_the_cards_own_picture_and_pasting_fetches_it(env):
    s, db, _calls = env
    client = TestClient(create_app(s, db), base_url="http://localhost")
    client.post("/grading/cards", data={"cards": TIDUS, "owner": "me"})
    page = client.get("/grading").text
    assert 'src="/refs/print-fic-213.jpg" alt="Tidus, Yuna&#39;s Guardian"' in page
    assert "/refs/print-fic-213.jpg" in client.get("/grading/cards/1").text
    assert client.get("/refs/print-fic-213.jpg").content == JPG


def test_the_pictures_command_names_what_it_could_not_find(env, capsys):
    s, db, calls = env
    grading.add_cards(db, f"{TIDUS}\n{GONE}", grading.ME, None)
    assert cli.main(["grading", "pictures", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "card 1 Tidus, Yuna's Guardian: look up fic 213" in out
    assert "would look up 2 of 2" in out and not calls
    assert cli.main(["grading", "pictures"]) == 1
    out = capsys.readouterr().out
    assert "card 2 Cloud Strife: no picture found" in out and "fetched 1 of 2" in out
    assert (s.refs_dir / "print-fic-213.jpg").exists()


def test_an_english_pokemon_card_is_found_by_psas_set_code_and_checked_by_name(env, monkeypatch):
    s, db, calls = env
    site = "https://limitlesstcg.com/cards/"
    pages = {
        "MEP/31": "<title>N&#039;s Zekrom - Mega Promos (MEP) #31</title>"
        f'<img src="{ART}MEP_031_R_EN_LG.png">',
        "TWM/86": f'<title>Flabébé - Twilight Masquerade (TWM) #86</title><img src="{ART}f_LG.png">',
        "30C/149": f'<title>Pikachu ex - 30th Celebration (30C) #149</title><img src="{ART}x_LG.png">',
    }

    def fake(url):
        calls.append(url)
        if url.startswith(ART):
            return JPG
        if url.removeprefix(site) not in pages:
            raise urllib.error.HTTPError(url, 404, "Not Found", None, None)
        return pages[url.removeprefix(site)].encode()

    monkeypatch.setattr(photos, "_get", fake)
    lines = [
        "2026 Pokemon Mep EN-Me Black Star Promo 031 N's Zekrom Ascended Heroes Elite Trainer Box",
        "2026 Pokemon 30C EN-30th Celebration Classic Collection 149 Lugia",
        POKE,
        "2024 Pokemon Twm EN-Twilight Masquerade 086 Flabebe",
    ]
    grading.add_cards(db, "\n".join(lines), grading.ME, None)
    got = [name for _, name in grading.fetch_pictures(db, s.refs_dir, pause=0)]
    assert got == [
        "print-pkm-mep-31.png",
        "",
        "",
        "print-pkm-twm-86.png",
    ]  # another card's page, and no set code: neither
    assert calls[:3] == [site + "MEP/31", ART + "MEP_031_R_EN_LG.png", site + "30C/149"]
    card = dict(db.one("SELECT * FROM grading_cards ORDER BY id"))
    assert grading.picture(card, s.refs_dir) == "print-pkm-mep-31.png"


def test_pasting_fetches_off_the_event_loop_and_only_the_cards_just_added(env, monkeypatch):
    s, db, calls = env
    app = create_app(s, db)
    on_loop = []
    real = photos._get  # pylint: disable=protected-access

    def noted(url):
        # asked of the thread itself: a thread's number is given out again once it has ended
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return real(url)

    monkeypatch.setattr(photos, "_get", noted)
    client = TestClient(app, base_url="http://localhost")
    client.post("/grading/cards", data={"cards": GONE, "owner": "me"})
    assert calls == [API + "fca/42"] and on_loop == [False]
    calls.clear()
    client.post("/grading/cards", data={"cards": TIDUS, "owner": "me"})
    assert calls == [API + "fic/213", ART + "tidus.jpg"]  # the first card is not asked for again


@pytest.mark.parametrize("code", [403, 429])
def test_a_refusal_stops_the_magic_cards_for_an_hour(env, monkeypatch, code):
    s, db, _calls = env
    grading.add_cards(db, "\n".join([TIDUS, VENOM, STAY]), grading.ME, None)
    asked = []

    def refuse(url):
        asked.append(url)
        raise urllib.error.HTTPError(url, code, "no", None, None)

    monkeypatch.setattr(photos, "_get", refuse)
    assert [name for _, name in grading.fetch_pictures(db, s.refs_dir)] == ["", "", ""]
    assert asked == [API + "fic/213"]
    assert db.get(printings.REFUSED, 0) > time.time() - 60
    grading.fetch_pictures(db, s.refs_dir)
    assert len(asked) == 1
    db.put(printings.REFUSED, time.time() - 3601)
    grading.fetch_pictures(db, s.refs_dir)
    assert len(asked) == 2


def test_magic_cards_are_asked_for_at_the_pace_of_their_service(env, monkeypatch):
    s, db, _calls = env
    grading.add_cards(db, f"{GONE}\n{TIDUS}", grading.ME, None)
    waits = []
    monkeypatch.setattr(printings, "PAUSE", 7)
    monkeypatch.setattr(grading.time, "sleep", waits.append)
    grading.fetch_pictures(db, s.refs_dir)
    assert waits == [7, 7]
