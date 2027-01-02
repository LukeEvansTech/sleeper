"""Another printing of a wanted Magic card: told by the title's number or the photo's drawing."""

import json
import time
import urllib.error

import pytest
from fastapi.testclient import TestClient
from sleeper import config, photos, pricecharting, printings, sweep
from sleeper.db import DB
from sleeper.web import create_app
from test_ledger import Browser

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
        one = {f"/{c['set']}/{c['collector_number']}": c for c in EVERY}
        found = [c for end, c in one.items() if url.endswith(end)]
        return json.dumps(found[0] if found else {"data": EVERY}).encode()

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
    assert [name for name, *_ in got["art"]] == ["print-fic-4.jpg", "print-old-9.jpg"]
    printings.others(db, db.wants()[0])
    assert len(asked) == 2  # kept


def test_an_alias_reprinted_with_the_same_number_and_drawing(env, monkeypatch):
    db, s, asked = env
    reprint = card("0212", "border", code="mh2") | {"set_name": "Modern Horizons 2"}
    ambiguous = card("212", "border", code="one")
    monkeypatch.setattr("test_printings.EVERY", [*EVERY, reprint, ambiguous])
    db.save_want(
        TERRA
        | {
            "who": "Other name (Terra, Herald of Hope) FIC #212 Surge Foil",
            "magic_names": ["Other name", "Terra, Herald of Hope"],
            "magic_set": "Final Fantasy Commander",
            "catalogue": "mtg|en|fic|212",
        },
        1,
    )
    listing(db, "1", "Terra #212 MH2", deal=1)
    listing(db, "2", "Modern Horizons 2 Terra #212", deal=1)
    listing(db, "3", "Terra #212 one of a kind", deal=1)
    assert printings.check(db, s, deals=True) == 2
    assert live(db) == ["3"] and len(asked) == 2


@pytest.mark.parametrize("kept", [{"names": ["terra herald of hope"]}, {}])
def test_an_older_kept_reply_is_asked_again_once_for_other_sets(env, monkeypatch, kept):
    db, _, asked = env
    w = db.wants()[0] | {"magic_names": ["Other name", "Terra, Herald of Hope"]}
    old = {k: v for k, v in printings.NONE.items() if k != "same_number"}
    db.put("printings:fic:212", old | kept | {"at": time.time()})
    printings.others(db, db.wants()[0])
    assert not asked  # a want without two names has no use for it

    def fail(url):
        asked.append(url)
        raise urllib.error.HTTPError(url, 404 if not kept else 500, "no", {}, None)

    monkeypatch.setattr(photos, "_get", fail)
    for _ in range(3):
        assert printings.others(db, w)["same_number"] == []
    assert len(asked) == 1


def test_a_number_that_is_another_card_tells_nothing(env):
    db, _, _ = env
    assert printings.others(db, TERRA | {"who": "Cloud FIC #212"}) == printings.NONE
    assert printings.others(db, TERRA)["numbers"]  # the same answer, kept, for the right name
    for who in ("Terra FIC #212", "Terra fic #212 borderless", "Terra #0212 Surge Foil"):
        assert printings.others(db, TERRA | {"set": "FIC", "who": who})["numbers"]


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
        ("Terra FIC#4", "4"),
        ("Terra FIC # 4", "4"),
        ("Terra Surge Foil 212 not the 223", ""),  # names the wanted one
        ("4 Terra Surge Foil", ""),  # a quantity
        ("Terra Surge Foil $223", ""),
        ("Terra Surge Foil 223/500", ""),
        ("Terra Surge Foil 223 / 500", ""),
        ("Terra Surge Foil 123 / 223", ""),
        ("Terra Surge Foil PSA 10 POP 223", ""),
        ("Terra Surge Foil 2025", ""),
        ("Terra Surge Foil", ""),
    ],
)
def test_the_number_in_a_title(title, number):
    assert printings.named(TERRA, title, ["204", "223", "4", "2025"]) == number


def test_a_title_with_another_number_is_taken_off_before_the_alerts(env):
    db, s, _ = env
    listing(db, "111", "Terra Surge Foil #223", deal=1)
    listing(db, "222", "Terra Surge Foil #212", deal=1)
    listing(db, "tcg333", "Terra Surge Foil #223")
    assert printings.check(db, s, deals=True) == 1
    assert live(db) == ["222", "tcg333"]
    assert printings.wrong(db, s) == {1: {"111"}} and not db.blocked()
    art = json.loads(db.one("SELECT art FROM listings WHERE item_id = '111'")["art"])
    assert art["verdict"] == "unwanted"  # its sale is no sale of this card
    sale = {"item_id": "111", "star": "-", "usd": 4, "date": "2026-12-02", "title": "Terra"}
    two = db.save_want(TERRA | {"who": "Terra, Herald of Hope FIC #223 Surge Foil"})
    assert pricecharting.store(db, db.want(1), [sale], "raw") == 0
    assert pricecharting.store(db, db.want(two), [sale], "raw") == 1  # it is one of this card
    db.run("DELETE FROM wants WHERE id = ?", two)
    db.run("UPDATE printing_checks SET made = made - 8 * 86400")
    assert printings.wrong(db, s) == {1: set()}  # a title can be corrected
    db.run("UPDATE printing_checks SET made = made + 8 * 86400")
    db.save_want(db.wants()[0] | {"need": "surge|223"}, 1)  # the want takes #223 too now
    assert printings.wrong(db, s) == {1: set()}


def test_a_photo_of_another_drawing_is_taken_off_and_each_photo_is_read_once(env, monkeypatch):
    db, s, _ = env
    listing(db, "111", "Terra Surge Foil")
    shows(monkeypatch, {"own.jpg": 58, "print-fic-4.jpg": 385})
    assert printings.check(db, s, deals=True) == 0  # no deal: it waits for the alerts
    assert printings.check(db, s, deals=False) == 1
    assert printings.wrong(db, s) == {1: {"111"}} and live(db) == []
    listing(db, "222", "Terra Surge Foil")
    shows(monkeypatch, {"own.jpg": 300, "print-fic-4.jpg": 385})  # not clearly the other one
    assert printings.check(db, s, deals=False) == 0 and live(db) == ["222"]
    shows(monkeypatch, {"print-fic-4.jpg": 385})
    assert printings.check(db, s, deals=False) == 0


def test_the_want_for_the_other_printing_still_finds_it(env):
    db, s, _ = env
    db.save_want(TERRA | {"who": "Terra, Herald of Hope FIC #223 Surge Foil", "need": "surge"})
    listing(db, "111", "Terra Surge Foil #223")
    assert printings.check(db, s, deals=False) == 1
    assert printings.wrong(db, s) == {1: {"111"}, 2: set()}


def test_a_sweep_takes_it_off_one_want_and_the_next_gives_it_to_the_other(env, monkeypatch):
    db, s, _ = env
    other = {"who": "Terra, Herald of Hope FIC #223 Surge Foil", "need": "surge", "raw_max": 9}
    db.save_want(TERRA | {"raw_max": 1}, 1)
    db.save_want(TERRA | other)
    monkeypatch.setattr(sweep.notify, "send", lambda *a, **k: "sent")
    shows(monkeypatch, {"own.jpg": 5, "print-fic-4.jpg": 385})
    row = {"id": "111", "title": "Terra Surge Foil", "price": "$4.00", "text": "Terra Surge Foil"}
    row["img"] = "https://i.example/s-l225.jpg"
    for want in (1, 2):  # the lowest ceiling takes a listing that fits both
        sweep.run(db, s, browser=lambda: Browser(lambda _n: [row]), notify_on=False)
        assert db.one("SELECT want_id FROM listings")["want_id"] == want
    assert live(db) == ["111"]
    assert '"off"' not in (db.one("SELECT art FROM listings")["art"] or "")


def test_a_drawing_the_want_also_takes_is_no_other(env, monkeypatch):
    db, s, _ = env
    db.save_want(TERRA | {"cards": "212, 223"}, 1)
    listing(db, "111", "Terra Surge Foil")
    shows(monkeypatch, {"own.jpg": 5, "print-fic-4.jpg": 385})
    assert printings.check(db, s, deals=False) == 0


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
    assert printings.own({"set": "FIN", "who": "Cloud #0564 Chocobo Track"}) == ("fin", "564")
    assert printings.own({"set": "FIN", "who": "Fang fin #526 borderless"}) == ("fin", "526")
    assert printings.own({"who": "Ixion #100"}) is None
    assert printings.own({"set": "FIN", "who": "Aerith PPRO #2025-3"}) == ("ppro", "2025-3")


def test_a_letter_is_part_of_the_number_and_the_id_pattern_names_wanted_ones():
    chocobo = {"set": "FIN", "who": "Traveling Chocobo FIN #551a", "id": "chocobo"}
    assert printings.named(chocobo, "Traveling Chocobo #551b", ["551", "551b"]) == "551b"
    assert printings.named(chocobo, "Traveling Chocobo #551A", ["551", "551b"]) == ""
    both = TERRA | {"id": "terra.*(204|212)"}
    assert printings.named(both, "Terra #204", ["204"]) == ""


def test_a_listing_taken_off_is_shown_on_its_card_and_put_back_for_good(env, monkeypatch):
    db, s, _ = env
    page = TestClient(create_app(s, db), base_url="https://sleeper.example")
    listing(db, "111", "Terra Surge Foil #223")
    listing(db, "222", "Terra Surge Foil")
    listing(db, "333", "Terra Surge Foil #204")
    shows(monkeypatch, {"own.jpg": 5, "print-fic-4.jpg": 385})
    assert "Taken off" not in page.get("/?want=1&show=all").text
    assert printings.check(db, s, deals=False) == 3 and live(db) == []
    db.run("INSERT INTO blocked (item_id, reason) VALUES ('333', 'fake')")
    why = {r["item_id"]: r["why"] for r in printings.taken_off(db, s, 1)}
    assert why == {"111": "The title says #223", "222": "The photo looks like FIC #4"}
    html = page.get("/?want=1&show=all").text
    assert "Taken off as the wrong version" in html and "/wants/1/put-back/111" in html
    for item in ("111", "222"):
        press = f"/wants/1/put-back/{item}?want=1&show=all&view=cards"
        got = page.post(press, follow_redirects=False)
        assert got.status_code == 303 and got.headers["location"] == "/?want=1&show=all&view=cards"
    assert live(db) == ["111", "222"] and printings.taken_off(db, s, 1) == []
    assert printings.wrong(db, s) == {1: {"333"}}  # the searches keep the other two again
    two = db.save_want(TERRA | {"who": "Terra, Herald of Hope FIC #223 Surge Foil"})
    assert printings.wrong(db, s) == {
        1: {"333"},
        two: {"111", "222"},
    }  # and no other want takes them
    db.run("DELETE FROM wants WHERE id = ?", two)
    db.run("UPDATE printing_checks SET made = made - 99 * 86400")
    db.run("UPDATE listings SET img = 'https://i.example/new/s-l225.jpg'")
    assert printings.check(db, s, deals=False) == 0 and live(db) == ["111", "222"]
    assert page.post("/wants/1/put-back/111").status_code == 404  # pressed twice


def test_only_a_listing_the_want_would_still_take_can_be_put_back(env):
    db, s, _ = env
    now = "2026-12-01T10:00"
    for n in range(1, 9):
        listing(db, str(n), "Terra Surge Foil #223")
    assert printings.check(db, s, deals=False) == 8
    db.run("UPDATE listings SET art = NULL")  # as saving the want does
    db.run("INSERT INTO blocked (item_id, reason) VALUES ('1', 'fake')")
    db.run(
        "INSERT INTO outcomes (item_id, status, checked_at, first_checked_at) "
        "VALUES ('2', 'sold', ?, ?)",
        *(now, now),
    )
    db.run(  # eBay said the listing is gone
        "INSERT INTO outcomes (item_id, status, checked_at, first_checked_at) "
        "VALUES ('8', 'missing', ?, ?)",
        *(now, now),
    )
    db.run("UPDATE listings SET auction = 1, ends = ? WHERE item_id = '3'", now)
    db.run("UPDATE listings SET auction = 1, ends = '2999-01-01T10:00' WHERE item_id = '4'")
    assert {r["item_id"] for r in printings.taken_off(db, s, 1)} == {"4", "5", "6", "7"}
    assert not any(
        printings.put_back(db, s, 1, n) for n in ("1", "2", "3", "8")
    )  # an old page's press
    run = sweep.runs.start(db, "schedule")  # its searches skipped the listing, and then Luke
    assert printings.put_back(db, s, 1, "4")
    sweep.store(db, run, [], [], [(1, "raw")])  # it does not retire what Luke put back
    assert live(db) == ["4"]
    db.save_want(db.want(1) | {"raw": False}, 1)
    assert printings.taken_off(db, s, 1) == [] and not printings.put_back(db, s, 1, "5")
    db.save_want(db.want(1) | {"raw": True}, 1)
    assert len(printings.taken_off(db, s, 1)) == 3
    db.mark_owned(1, "PSA 10")
    assert printings.taken_off(db, s, 1) == [] and not printings.put_back(db, s, 1, "5")


def test_the_reason_names_the_printing_as_its_number_is_written():
    said = printings._why  # pylint: disable=protected-access
    assert said("print-ppro-2025_3.jpg") == "The photo looks like PPRO #2025-3"
    assert said("551b") == "The title says #551b"
    assert said("Modern Horizons 2") == "The title says Modern Horizons 2"  # another set's reprint


@pytest.mark.parametrize("verdict", ["match", "differs"])
def test_no_photo_or_other_search_takes_a_listing_put_back(env, monkeypatch, verdict):
    db, s, _ = env
    two = db.save_want(TERRA | {"family": 1, "who": "Terra, Herald of Hope FIC #212 alternate"})
    listing(db, "111", "Terra Surge Foil #212", deal=1)
    monkeypatch.setattr(  # the sibling's art, or neither's
        photos,
        "check",
        lambda w, *_: photos_say(verdict if w["_id"] == two else "differs"),
    )
    wants = {w["_id"]: w for w in db.wants()}

    def after_the_check():
        db.run("UPDATE listings SET art = NULL, want_id = 1")
        sweep.photo_check(db, s, None, wants, 1)
        r = db.one("SELECT want_id, art FROM listings")
        return r["want_id"], r["art"] and json.loads(r["art"])["verdict"]

    assert after_the_check() == ((two, "match") if verdict == "match" else (1, "differs"))
    db.run(
        "INSERT INTO printing_checks (item_id, want_id, basis, img, other, made) "
        "VALUES ('111', 1, ?, '', '', 0)",
        printings.KEPT,
    )
    assert after_the_check() == (1, None)
    # a search for the other want, begun before Put back
    row = dict(db.one("SELECT * FROM listings")) | {"want_id": two}
    sweep.store(db, 2, [row], [], [])
    assert db.one("SELECT want_id FROM listings")["want_id"] == 1
    db.run("DELETE FROM wants WHERE id = 1")
    sweep.store(db, 3, [row], [], [])
    assert db.one("SELECT want_id FROM listings")["want_id"] == two


def photos_say(verdict):
    return {"verdict": verdict, "score": 1, "ref": None, "photo": "111.jpg"}


def test_a_selected_paused_want_still_checks_the_collector_number(env):
    db, s, _ = env
    db.run("UPDATE wants SET enabled=0 WHERE id=1")
    listing(db, "111", "Terra Surge Foil #223", deal=1)
    listing(db, "222", "Terra Surge Foil #212", deal=1)
    selected = {w["_id"]: w for w in db.asleep()}
    assert printings.check(db, s, deals=True, selected=selected) == 1
    assert live(db) == ["222"]


def test_printing_rows_use_the_saved_printing_without_fetching(env, monkeypatch):
    from sleeper import checklists

    db, _, asked = env
    monkeypatch.setattr(checklists, "load", lambda: [])
    want = TERRA | {"who": "Terra FIC #212", "lang": "japanese"}
    assert checklists.printing(db, want)["printing_rows"] == [
        ["Final Fantasy", "FIC #212", "Japanese"]
    ]
    assert not asked
    data = card("212", "border") | {
        "promo_types": ["surgefoil"],
        "border_color": "borderless",
        "rarity": "rare",
        "lang": "en",
    }
    monkeypatch.setattr(
        printings, "_ask", lambda url: {"data": EVERY} if url.endswith("/prints") else data
    )
    printings.others(db, want)
    assert checklists.printing(db, want)["printing_rows"] == [
        ["Surge foil", "Borderless", "Rare"],
        ["Final Fantasy", "FIC #212", "Japanese"],
    ]


def test_generic_foil_requires_a_foil_only_printing():
    assert printings.details({"finishes": ["foil"]})["finish"] == "Foil"
    assert printings.details({"finishes": ["nonfoil", "foil"]})["finish"] == ""


def test_an_old_cache_entry_waits_for_its_regular_refresh(env, monkeypatch):
    from sleeper import checklists

    db, _, asked = env
    monkeypatch.setattr(checklists, "load", lambda: [])
    cached = printings.NONE | {"names": ["terra"], "at": time.time()}
    db.put("printings:fic:212", cached)
    assert printings.others(db, TERRA) == cached
    assert checklists.printing(db, TERRA)["printing_rows"] == [
        ["Surge foil", "Borderless"],
        ["Final Fantasy", "FIC #212"],
    ]
    assert not asked


def test_only_unchanged_unclear_psa_scans_get_a_second_look(env, monkeypatch):
    db, s, _ = env
    wants = {w["_id"]: w for w in db.wants()}
    refs = photos.cache_key(s, wants[1], wants)
    for item, kind, verdict in [
        ("1", "psa", "unclear"),
        ("2", "psa", "differs"),
        ("3", "raw", "unclear"),
        ("4", "psa", "unclear"),
    ]:
        listing(db, item, "Terra Surge Foil #212", deal=1, kind=kind)
        art = {"verdict": verdict, "photo": item + ".jpg", "refs": refs}
        db.run(
            "UPDATE listings SET art = ?, changed_photo = ? WHERE item_id = ?",
            json.dumps(art),
            item == "4",
            item,
        )
    listing(db, "5", "Terra Surge Foil #212", deal=1, kind="psa")
    calls = []

    def first_pass(_w, item, *_args):
        assert item in ("5", "5_0")  # no repeat downloads or gallery calls for saved checks
        if item == "5":
            return {"verdict": "differs", "score": 5, "photo": "5.jpg"}
        return {"verdict": "unclear", "score": 27, "photo": item + ".jpg"}

    def crop(_w, _s, art):
        calls.append(art["photo"])
        return art | {
            "crop_checked": True,
            "verdict": "match" if art["photo"] == "1.jpg" else "unclear",
        }

    monkeypatch.setattr(photos, "check", first_pass)
    monkeypatch.setattr(photos, "recheck_slab", crop)
    gallery = Browser([])
    monkeypatch.setattr(gallery, "item_photos", lambda _: ["https://example.test/5.jpg"])
    for _ in range(2):
        sweep.photo_check(db, s, gallery, wants, 1)
    assert sorted(calls) == ["1.jpg", "5_0.jpg"]
    saved = json.loads(db.one("SELECT art FROM listings WHERE item_id = '1'")["art"])
    assert saved["verdict"] == "match" and saved["refs"] == refs
