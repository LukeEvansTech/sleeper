"""Another printing of a wanted Magic card: told by the title's number or the photo's drawing."""

import json
import urllib.error

import pytest
from sleeper import config, photos, printings
from sleeper.db import DB

TERRA = {
    "set": "FIN",
    "nostar": True,
    "who": "Terra, Herald of Hope FIC #212 Borderless, Surge Foil",
    "q": "terra surge foil psa 10",
    "rawq": "terra surge foil",
    "need": "(?:\\b0?212\\b|surge)",
    "refs": ["own.jpg"],
}


def card(number, drawing, code="fic", name="Terra, Herald of Hope"):
    art = {"large": f"https://cards.example/{code}-{number}.jpg"}
    return {
        "name": name,
        "set": code,
        "collector_number": number,
        "illustration_id": drawing,
        "image_uris": art,
        "prints_search_uri": "https://api.example/prints",
    }


EVERY = [card("4", "plain"), card("204", "border"), card("212", "border"), card("223", "plain")]
EVERY += [card("9", "old", code="old")]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    monkeypatch.setenv("SLEEPER_PUBLIC_URL", "https://sleeper.example")
    s = config.load()
    db = DB(s.common.db_path)
    asked = []

    def get(url):
        asked.append(url)
        return json.dumps({"data": EVERY} if url.endswith("prints") else EVERY[2]).encode()

    monkeypatch.setattr(printings, "PAUSE", 0)
    monkeypatch.setattr(photos, "_get", get)
    monkeypatch.setattr(photos, "_save", lambda url, f: True)
    monkeypatch.setattr(photos, "download", lambda src, dest: None)
    db.save_want(dict(TERRA))
    return db, s, asked


def listing(db, item, title, deal=0, want=1, kind="raw"):
    db.run(
        "INSERT INTO listings (item_id, kind, want_id, title, usd, star, img, deal, active, "
        "first_seen, last_seen, first_run, last_run) VALUES (?, ?, ?, ?, 4, '-', "
        "'https://i.example/s-l225.jpg', ?, 1, '2026-12-01', '2026-12-01', 1, 1)",
        *(item, kind, want, title, deal),
    )


def live(db):
    return [r["item_id"] for r in db.all("SELECT item_id FROM listings WHERE active = 1")]


def shows(monkeypatch, scores):
    """The photo scores this against each file name; 0 for the rest."""
    monkeypatch.setattr(photos, "download", lambda src, dest: dest)
    monkeypatch.setattr(photos, "refs_for", lambda w, d: [d / "own.jpg"])
    monkeypatch.setattr(photos, "score", lambda p, f, side=None: scores.get(f.name, 0))


def test_scryfall_names_the_numbers_and_only_the_other_drawings(env):
    db, _, asked = env
    got = printings.others(db, db.wants()[0])
    assert got["numbers"] == ["204", "223", "4"]
    assert [name for name, _ in got["art"]] == ["print-fic-4.jpg", "print-old-9.jpg"]
    printings.others(db, db.wants()[0])
    assert len(asked) == 2  # kept


def test_a_number_that_is_another_card_tells_nothing(env):
    db, _, _ = env
    assert printings.others(db, TERRA | {"who": "Cloud FIC #212"}) == printings.NONE
    assert printings.others(db, TERRA)["numbers"]  # the same answer, kept, for the right name


def test_a_refusal_stops_every_call_for_an_hour(env, monkeypatch):
    db, _, _ = env
    calls = []

    def refuse(url):
        calls.append(url)
        raise urllib.error.HTTPError(url, 429, "slow down", {}, None)

    monkeypatch.setattr(photos, "_get", refuse)
    for _ in range(3):
        assert printings.others(db, db.wants()[0]) == printings.NONE
    assert len(calls) == 1


@pytest.mark.parametrize(
    "title, number",
    [
        ("Terra, Herald of Hope (Surge Foil) #223 NM", "223"),
        ("terra herald of hope surge foil m 0223", "223"),
        ("Terra Surge Foil #4", "4"),
        ("Terra Surge Foil 212 not the 223", ""),  # names the wanted one
        ("4 Terra Surge Foil", ""),  # a quantity
        ("Terra Surge Foil $223", ""),
        ("Terra Surge Foil 223/500", ""),
        ("Terra Surge Foil 2025", ""),
        ("Terra Surge Foil", ""),
    ],
)
def test_the_number_in_a_title(title, number):
    assert printings.named(TERRA, title, ["204", "223", "4", "2025"]) == number


def test_a_title_with_another_number_is_blocked_before_the_alerts(env):
    db, s, _ = env
    listing(db, "111", "Terra Surge Foil #223", deal=1)
    listing(db, "222", "Terra Surge Foil #212", deal=1)
    listing(db, "tcg333", "Terra Surge Foil #223")
    assert printings.check(db, s, deals=True) == 1
    assert live(db) == ["222", "tcg333"]
    row = db.one("SELECT reason FROM blocked WHERE item_id = '111'")
    assert row["reason"] == "another printing: #223"


def test_a_photo_of_another_drawing_is_blocked_and_each_photo_is_read_once(env, monkeypatch):
    db, s, _ = env
    listing(db, "111", "Terra Surge Foil")
    shows(monkeypatch, {"own.jpg": 58, "print-fic-4.jpg": 385})
    assert printings.check(db, s, deals=True) == 0  # no deal: it waits for the alerts
    assert printings.check(db, s, deals=False) == 1
    row = db.one("SELECT reason FROM blocked")
    assert row["reason"] == "another printing: fic-4" and live(db) == []
    listing(db, "222", "Terra Surge Foil")
    shows(monkeypatch, {"own.jpg": 300, "print-fic-4.jpg": 385})  # not clearly the other one
    assert printings.check(db, s, deals=False) == 0 and live(db) == ["222"]
    shows(monkeypatch, {"print-fic-4.jpg": 385})
    assert printings.check(db, s, deals=False) == 0


def test_a_listing_of_another_wanted_printing_goes_to_that_want(env, monkeypatch):
    db, s, _ = env
    db.save_want(
        {"set": "FIN", "who": "Cloud FIN #1", "q": "surge", "rawq": "surge", "nostar": True}
    )
    db.save_want(
        TERRA | {"who": "Terra, Herald of Hope FIC #223 Surge Foil", "need": "surge", "raw_max": 5}
    )
    listing(db, "111", "Terra Surge Foil #223")
    assert printings.check(db, s, deals=False) == 1
    row = db.one("SELECT want_id, cap, deal FROM listings WHERE active = 1")
    assert (row["want_id"], row["cap"], row["deal"]) == (3, 5, 1)
    assert printings.check(db, s, deals=False) == 0  # it stays there


def test_one_failed_card_or_picture_is_asked_again_later_and_stops_nothing(env, monkeypatch):
    db, s, asked = env
    listing(db, "111", "Terra Surge Foil", deal=1)
    listing(db, "222", "Terra Surge Foil", deal=1)

    def broken(*_):
        asked.append("x")
        raise TimeoutError

    get = photos._get  # pylint: disable=protected-access
    monkeypatch.setattr(photos, "_get", broken)
    assert printings.check(db, s, deals=True) == 0 and len(asked) == 1  # once, not per listing
    db.run("DELETE FROM kv WHERE key LIKE 'printings:%'")
    monkeypatch.setattr(photos, "_get", get)
    shows(monkeypatch, {"own.jpg": 5, "print-fic-4.jpg": 385})
    monkeypatch.setattr(photos, "_save", broken)
    assert printings.check(db, s, deals=True) == 0 and len(live(db)) == 2
    monkeypatch.setattr(photos, "_save", lambda url, f: True)
    shows(monkeypatch, {"own.jpg": -1, "print-fic-4.jpg": 385})  # the wanted art is unreadable
    assert printings.check(db, s, deals=True) == 0
    shows(monkeypatch, {"own.jpg": 5, "print-fic-4.jpg": 385})
    assert printings.check(db, s, deals=True) == 2


def test_a_changed_photo_is_compared_again(env, monkeypatch):
    db, s, _ = env
    listing(db, "111", "Terra Surge Foil")
    shows(monkeypatch, {"own.jpg": 300})
    assert printings.check(db, s, deals=False) == 0
    shows(monkeypatch, {"print-fic-4.jpg": 385})
    assert printings.check(db, s, deals=False) == 0  # the same photo is not read again
    db.run("UPDATE listings SET img = 'https://i.example/new/s-l225.jpg'")
    assert printings.check(db, s, deals=False) == 1


def test_only_magic_wants_are_checked():
    assert printings.own({"set": "PKM", "who": "Pikachu SVP #85"}) is None
    assert printings.own({"set": "FIN", "who": "Cloud"}) is None
    assert printings.own({"set": "FIN", "who": "Cloud FIN #0564"}) == ("fin", "564")
    assert printings.own({"set": "FIN", "who": "Aerith PPRO #2025-3"}) == ("ppro", "2025-3")


def test_a_letter_is_part_of_the_number_and_the_id_pattern_names_wanted_ones():
    chocobo = {"set": "FIN", "who": "Traveling Chocobo FIN #551a", "id": "chocobo"}
    assert printings.named(chocobo, "Traveling Chocobo #551b", ["551", "551b"]) == "551b"
    assert printings.named(chocobo, "Traveling Chocobo #551A", ["551", "551b"]) == ""
    both = TERRA | {"id": "terra.*(204|212)"}
    assert printings.named(both, "Terra #204", ["204"]) == ""
