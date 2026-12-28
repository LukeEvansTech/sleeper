"""The format badge, the Gixen link and the slab check that drops CGC slabs sold as PSA 10."""

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from fieldkit.llm import parse_json
from sleeper import config, match, slab, sweep, web
from sleeper.db import DB
from sleeper.web import create_app
from test_web import ROW, FakeBrowser

FIXED = {**ROW, "id": "333", "text": "PSA 10 Vegito BT7-118 SPR $700.00 +$5.64 delivery"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    s = config.load()
    db = DB(s.common.db_path)
    client = TestClient(create_app(s, db), base_url="http://localhost")
    monkeypatch.setattr(sweep.notify, "send", lambda *a, **k: "sent")
    client.post(
        "/api/import",
        json={"wants": [{"set": "DBS", "who": "Vegito", "q": "v", "max": {"any": 1150}}]},
    )
    sweep.run(db, s, browser=lambda: FakeBrowser([ROW, FIXED]))
    return s, db, client


def test_tiles_say_auction_or_buy_it_now_and_auctions_link_to_gixen(env):
    _, _, client = env
    html = client.get("/?show=all").text
    assert '<span class="badge">Auction</span>' in html
    assert '<span class="badge">Buy it now</span>' in html
    assert "gixen.com/autosnipe.php?itemid=111" in html  # the auction only
    assert "maxbid" not in html  # its currency is unknown (browser search), so no bid is filled in
    assert "itemid=333" not in html
    assert "autosnipe.php?itemid=111" in client.get("/deal/111/psa").text


def test_fold_names_the_active_filters_even_without_results(env):
    _, _, client = env
    page = client.get("/?kind=psa&buy=bin&held=none&q=nomatch").text
    assert 'id="filter-summary">Filters (3) · To find · Graded · Buy now</span>' in page


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_block_explains_the_permanent_change_and_returns_to_the_filtered_list(env, scheme):
    s, db, client = env
    assert 'target="_blank" rel="noopener">Open on eBay' in client.get("/deal/333/psa").text
    previous = f"{scheme}://localhost/?show=all&kind=psa"
    detail = client.get("/deal/333/psa", headers={"referer": previous}).text
    assert "Block listing" in detail and "Dismiss" not in detail
    assert "stops future alerts" in detail and "snipe is not cancelled" in detail
    assert 'name="filters" value="show=all&amp;kind=psa"' in detail
    assert "333" not in db.blocked()
    gone = client.post(
        "/deal/333/psa/block",
        data={"reason": "wrong card", "filters": "show=all&kind=psa&next=//elsewhere.example"},
        follow_redirects=False,
    )
    assert gone.headers["location"] == "/?show=all&kind=psa" and "333" in db.blocked()
    sweep.run(db, s, browser=lambda: FakeBrowser([ROW, FIXED]))  # still on eBay, still gone here
    assert "/deal/333/" not in client.get("/?show=all").text


def test_the_gixen_bid_is_the_max_bid_and_never_zero_or_infinite():
    class V:
        def __init__(self, snipe):
            self.snipe = snipe

    assert web.snipe_bid({"v": V(461.98)}) == 461.98
    assert web.snipe_bid({"v": V(None)}) is None  # no bid keeps it a deal, or below the minimum
    assert web.snipe_bid({"v": V(0.0)}) is None
    assert web.gixen_link("111", None) == "https://www.gixen.com/autosnipe.php?itemid=111"


def test_titles_naming_another_grader_are_not_psa_10():
    w = {"set": "FIN", "who": "Vivi", "q": "vivi psa 10"}
    assert match.keep(w, "psa", "Vivi Ornitier #0570 PSA 10", "")
    assert not match.keep(w, "psa", "Vivi Ornitier #0570 CGC 9 not PSA 10", "")


def _parse(text):
    return slab.parse(parse_json(text))


def test_slab_reads_rule_out_other_graders_and_lower_grades():
    assert slab.wrong(_parse('{"grader": "CGC", "grade": "9", "sure": true}')) == "slab is CGC 9"
    assert slab.wrong(_parse('{"grader": "PSA", "grade": "9", "sure": true}')) == "slab is PSA 9"
    assert slab.wrong(_parse('{"grader": "PSA", "grade": "10", "sure": true}')) == ""
    assert slab.wrong(_parse('{"grader": "CGC", "grade": "9", "sure": false}')) == ""
    assert (
        slab.wrong(_parse('{"grader": "NONE", "grade": "", "sure": true}'))
        == "no slab in the photo"
    )
    assert slab.wrong(_parse('{"grader": "NONE", "grade": "", "sure": false}')) == ""
    assert slab.wrong(_parse('{"grader": "PSA", "grade": "10.00", "sure": true}')) == ""
    assert slab.wrong(_parse('{"grader": "PSA", "grade": "unreadable", "sure": true}')) == ""
    assert _parse("no idea") is None


def test_slab_labels_naming_another_language_rule_out_the_listing():
    jp = _parse('{"grader": "PSA", "grade": "10", "lang": "JAPANESE", "sure": true}')
    assert slab.wrong(jp) == "slab says Japanese"  # an English want: the label reads BT/FMA JP
    assert slab.wrong(jp, "japanese") == ""
    cn = _parse('{"grader": "PSA", "grade": "10", "lang": "chinese", "sure": true}')
    assert slab.wrong(cn, "chinese") == ""
    assert slab.wrong(cn, "japanese") == "slab says Chinese"
    plain = _parse('{"grader": "PSA", "grade": "10", "lang": "", "sure": true}')
    assert slab.wrong(plain, "japanese") == ""  # no language on the label: inconclusive
    assert slab.wrong(_parse('{"grader": "PSA", "grade": "", "lang": "KOREAN", "sure": true}')) == (
        "slab says Korean"
    )
    assert _parse('{"grader": "PSA", "grade": "10", "lang": "klingon", "sure": true}')["lang"] == ""
    other = _parse('{"grader": "PSA", "grade": "10", "lang": "OTHER", "sure": true}')
    assert slab.wrong(other) == ""  # what the model said of English Final Fantasy MTG labels
    cached = {"grader": "PSA", "grade": "10", "lang": "OTHER", "sure": True}  # stored, never parsed
    assert slab.wrong(cached) == ""  # 15 English slabs blocked on 2026-11-17 by a re-check
    unsure = _parse('{"grader": "PSA", "grade": "10", "lang": "JAPANESE", "sure": false}')
    assert slab.wrong(unsure) == ""


def test_a_foil_want_takes_only_a_label_that_says_foil():
    foil, plain, unread = (
        _parse('{"grader": "PSA", "grade": "10", "foil": %s, "sure": true}' % f)
        for f in ("true", "false", "null")
    )
    want = {"foil": True}
    assert slab.wrong(plain, want) == slab.NOT_FOIL
    assert slab.wrong(foil, want) == "" and slab.wrong(unread, want) == ""  # null: inconclusive
    assert slab.wrong(plain) == "" and slab.wrong(plain, {"lang": "japanese"}) == ""
    old = {"grader": "PSA", "grade": "10", "lang": "", "sure": True}  # read before foil was asked
    assert slab.wrong(old, want) == "" and slab.stale(old, want) and not slab.stale(old, {})
    assert not slab.stale(plain, want) and not slab.stale({"failed": "2026-12-12"}, want)
    # an unread finish is tried again on a new photo, for a foil want only
    assert slab.unsure(unread, want) and not slab.unsure(unread) and not slab.unsure(plain, want)


def test_a_cgc_slab_titled_psa_10_is_dropped(env, monkeypatch):
    s, db, _ = env
    s = replace(s, common=replace(s.common, llm_url="http://llm.invalid"))

    def download(_src, dest):
        dest.write_bytes(b"x" * 2000)
        return dest

    def read(_llm, _db, photo):  # listing 111's slab is a CGC 9
        if photo.name.startswith("111"):
            return {"grader": "CGC", "grade": "9", "sure": True}
        return {"grader": "PSA", "grade": "10", "sure": True}

    monkeypatch.setattr(sweep.photos, "download", download)
    monkeypatch.setattr(sweep.slab, "read", read)
    db.run("UPDATE listings SET art = NULL")
    run_id = db.one("SELECT max(id) AS n FROM runs")["n"]
    assert sweep.slab_check(db, s, run_id) == 1
    assert db.one("SELECT reason FROM blocked WHERE item_id = '111'")["reason"] == "slab is CGC 9"
    assert db.one("SELECT active FROM listings WHERE item_id = '111'")["active"] == 0
    assert db.one("SELECT active FROM listings WHERE item_id = '333'")["active"] == 1
    assert sweep.slab_check(db, s, run_id) == 0  # each listing is read once


def test_a_japanese_slab_for_an_english_want_is_dropped(env, monkeypatch):
    s, db, _ = env
    s = replace(s, common=replace(s.common, llm_url="http://llm.invalid"))

    def download(_src, dest):
        dest.write_bytes(b"x" * 2000)
        return dest

    asked = []

    def read(_llm, _db, photo):  # listing 111's label reads "... JP"
        asked.append(photo.name)
        lang = "JAPANESE" if photo.name.startswith("111") else ""
        return {"grader": "PSA", "grade": "10", "lang": lang, "sure": True}

    monkeypatch.setattr(sweep.photos, "download", download)
    monkeypatch.setattr(sweep.slab, "read", read)
    # Both labels were read before the language question was asked: each is read again.
    old = '{"grader": "PSA", "grade": "10", "sure": true, "photo": ""}'
    db.run("UPDATE listings SET art = NULL, slab = ?", old)
    run_id = db.one("SELECT max(id) AS n FROM runs")["n"]
    assert sweep.slab_check(db, s, run_id) == 1
    assert len(asked) == 2
    assert db.one("SELECT active FROM listings WHERE item_id = '111'")["active"] == 0
    assert not db.blocked()  # a want for the Japanese card may still take it
    assert db.one("SELECT active FROM listings WHERE item_id = '333'")["active"] == 1
    assert sweep.slab_check(db, s, run_id) == 0
    assert len(asked) == 2  # read once more, not every sweep


def test_slab_reads_rotate_failures_and_hold_unread_deals(env, monkeypatch):
    s, db, _ = env
    s = replace(s, common=replace(s.common, llm_url="http://llm.invalid"))
    monkeypatch.setattr(sweep, "MAX_SLAB_READS", 1)

    def download(_src, dest):
        dest.write_bytes(b"x" * 2000)
        return dest

    asked = []
    monkeypatch.setattr(sweep.photos, "download", download)
    monkeypatch.setattr(sweep.slab, "read", lambda *a: asked.append(a[2].name))  # always fails
    db.run("UPDATE listings SET art = NULL, deal = 1")
    run_id = db.one("SELECT max(id) AS n FROM runs")["n"]
    sweep.slab_check(db, s, run_id)
    first = asked[-1]
    held = db.one("SELECT deal FROM listings WHERE item_id != ?", first.split(".")[0])
    assert held["deal"] == 0  # over the limit: no alert before its slab is read
    db.run("UPDATE listings SET deal = 1")
    sweep.slab_check(db, s, run_id)
    assert asked[-1] != first  # the failed one waits behind the never-tried one
    assert (
        db.one("SELECT count(*) AS n FROM listings WHERE active = 1")["n"] == 2
    )  # failures drop nothing


def test_the_gixen_bid_is_filled_in_only_for_dollar_listings(env):
    _, db, client = env
    db.run("UPDATE listings SET cur = 'USD' WHERE item_id = '111'")
    assert "autosnipe.php?itemid=111&amp;maxbid=" in client.get("/?show=all").text
    db.run("UPDATE listings SET cur = 'CAD' WHERE item_id = '111'")
    assert "maxbid" not in client.get("/?show=all").text


def test_a_cached_no_slab_read_is_dropped_without_reading_again(env, monkeypatch):
    s, db, _ = env
    s = replace(s, common=replace(s.common, llm_url="http://llm.invalid"))
    monkeypatch.setattr(sweep.slab, "read", lambda *a: pytest.fail("cached read re-read"))
    db.run("UPDATE listings SET art = NULL")
    db.run(
        "UPDATE listings SET slab = ? WHERE item_id = '111'",
        '{"grader": "NONE", "grade": "", "lang": "", "sure": true, "photo": "", "prompt": 2}',
    )
    db.run(
        "UPDATE listings SET slab = ? WHERE item_id = '333'",
        '{"grader": "PSA", "grade": "10", "lang": "", "sure": true, "photo": ""}',
    )
    run_id = db.one("SELECT max(id) AS n FROM runs")["n"]
    assert sweep.slab_check(db, s, run_id) == 1
    held = db.one("SELECT active, deal FROM listings WHERE item_id = '111'")
    assert held["deal"] == 0 and held["active"] == 1  # held, not blocked: still in All live
    assert db.one("SELECT count(*) AS n FROM blocked")["n"] == 0
    assert db.one("SELECT deal FROM listings WHERE item_id = '333'")["deal"] == 1


def test_a_bare_gallery_scan_is_checked_against_the_main_photo(env, monkeypatch):
    s, db, _ = env
    s = replace(s, common=replace(s.common, llm_url="http://llm.invalid"))

    def download(_src, dest):
        dest.write_bytes(b"x" * 2000)
        return dest

    def read(_llm, _db, photo):  # the gallery scan is bare, the main photo a slab
        if "_" in photo.stem:
            return {"grader": "NONE", "grade": "", "lang": "", "sure": True}
        return {"grader": "PSA", "grade": "10", "lang": "", "sure": True}

    monkeypatch.setattr(sweep.photos, "download", download)
    monkeypatch.setattr(sweep.slab, "read", read)
    db.run("UPDATE listings SET art = ?", '{"verdict": "match", "photo": "111_2.jpg"}')
    (s.photos_dir / "111_2.jpg").write_bytes(b"x" * 2000)
    run_id = db.one("SELECT max(id) AS n FROM runs")["n"]
    assert sweep.slab_check(db, s, run_id) == 0
    assert db.one("SELECT active FROM listings WHERE item_id = '111'")["active"] == 1
    monkeypatch.setattr(sweep.slab, "read", lambda *a: pytest.fail("unchanged photo re-read"))
    assert sweep.slab_check(db, s, run_id) == 0


def test_a_failed_main_photo_read_is_retried(env, monkeypatch):
    s, db, _ = env
    s = replace(s, common=replace(s.common, llm_url="http://llm.invalid"))
    monkeypatch.setattr(sweep.photos, "download", lambda _src, _dest: None)
    monkeypatch.setattr(
        sweep.slab, "read", lambda *a: {"grader": "NONE", "grade": "", "lang": "", "sure": True}
    )
    db.run("UPDATE listings SET art = ?", '{"verdict": "match", "photo": "111_2.jpg"}')
    (s.photos_dir / "111_2.jpg").write_bytes(b"x" * 2000)
    run_id = db.one("SELECT max(id) AS n FROM runs")["n"]
    sweep.slab_check(db, s, run_id)
    read = db.one("SELECT slab, deal FROM listings WHERE item_id = '111'")
    assert "failed" in read["slab"] and read["deal"] == 0  # retried next sweep, held till then


def test_a_cached_gallery_no_slab_read_checks_the_main_photo(env, monkeypatch):
    s, db, _ = env
    s = replace(s, common=replace(s.common, llm_url="http://llm.invalid"))

    def download(_src, dest):
        dest.write_bytes(b"x" * 2000)
        return dest

    seen = []

    def read(_llm, _db, photo):  # both photos of 111 are bare: a raw card
        seen.append(photo.name)
        return {"grader": "NONE", "grade": "", "lang": "", "sure": True}

    monkeypatch.setattr(sweep.photos, "download", download)
    monkeypatch.setattr(sweep.slab, "read", read)
    db.run("UPDATE listings SET art = NULL")
    db.run("UPDATE listings SET art = ? WHERE item_id = '111'", '{"photo": "111_2.jpg"}')
    db.run(
        "UPDATE listings SET slab = ? WHERE item_id = '111'",
        '{"grader": "NONE", "grade": "", "lang": "", "sure": true, "photo": "111_2.jpg", "prompt": 2}',
    )
    db.run(
        "UPDATE listings SET slab = ? WHERE item_id = '333'",
        '{"grader": "PSA", "grade": "10", "lang": "", "sure": true, "photo": ""}',
    )
    (s.photos_dir / "111_2.jpg").write_bytes(b"x" * 2000)
    run_id = db.one("SELECT max(id) AS n FROM runs")["n"]
    assert sweep.slab_check(db, s, run_id) == 1
    assert seen == ["111_2.jpg", "111.jpg"]


def test_main_photo_fallbacks_count_against_the_read_limit(env, monkeypatch):
    s, db, _ = env
    s = replace(s, common=replace(s.common, llm_url="http://llm.invalid"))
    monkeypatch.setattr(sweep, "MAX_SLAB_READS", 1)
    calls = []
    monkeypatch.setattr(
        sweep.slab,
        "read",
        lambda *a: calls.append(1) or {"grader": "NONE", "grade": "", "lang": "", "sure": True},
    )
    monkeypatch.setattr(sweep.photos, "download", lambda _src, dest: dest)
    db.run("UPDATE listings SET art = ?", '{"verdict": "match", "photo": "111_2.jpg"}')
    (s.photos_dir / "111_2.jpg").write_bytes(b"x" * 2000)
    run_id = db.one("SELECT max(id) AS n FROM runs")["n"]
    sweep.slab_check(db, s, run_id)
    assert len(calls) == 1
    assert db.one("SELECT deal FROM listings WHERE item_id = '111'")["deal"] == 0  # held
    # next sweep: the deal is back, the budget goes elsewhere, and it stays held
    db.run("UPDATE listings SET deal = 1 WHERE item_id = '111'")
    monkeypatch.setattr(sweep, "MAX_SLAB_READS", 0)
    sweep.slab_check(db, s, run_id)
    assert db.one("SELECT deal FROM listings WHERE item_id = '111'")["deal"] == 0
    # and a failed retry of the gallery photo keeps it held too
    db.run("UPDATE listings SET deal = 1 WHERE item_id = '111'")
    monkeypatch.setattr(sweep, "MAX_SLAB_READS", 5)
    monkeypatch.setattr(sweep.slab, "read", lambda *a: None)
    sweep.slab_check(db, s, run_id)
    assert db.one("SELECT deal FROM listings WHERE item_id = '111'")["deal"] == 0
    assert '"pending": true' in db.one("SELECT slab FROM listings WHERE item_id = '111'")["slab"]


def test_none_reads_from_the_old_prompt_are_read_again():
    old = {"slab": '{"grader": "NONE", "grade": "", "lang": "", "sure": false, "photo": ""}'}
    new = {"slab": '{"grader": "NONE", "lang": "", "sure": false, "photo": "", "prompt": 2}'}
    due = sweep._slab_due  # pylint: disable=protected-access
    assert due(old, "") == "0"
    assert due(new, "") == "~"


def test_a_pending_check_goes_straight_to_the_main_photo(env, monkeypatch):
    s, db, _ = env
    s = replace(s, common=replace(s.common, llm_url="http://llm.invalid"))
    seen = []

    def read(_llm, _db, photo):
        seen.append(photo.name)
        return {"grader": "PSA", "grade": "10", "lang": "", "sure": True}

    monkeypatch.setattr(sweep.photos, "download", lambda _src, dest: dest)
    monkeypatch.setattr(sweep.slab, "read", read)
    db.run("UPDATE listings SET art = NULL")
    db.run("UPDATE listings SET art = ? WHERE item_id = '111'", '{"photo": "111_2.jpg"}')
    db.run(
        "UPDATE listings SET slab = ? WHERE item_id = '111'",
        '{"failed": "2026-11-17T00:00:00", "pending": true}',
    )
    db.run(
        "UPDATE listings SET slab = ? WHERE item_id = '333'",
        '{"grader": "PSA", "grade": "10", "lang": "", "sure": true, "photo": ""}',
    )
    (s.photos_dir / "111_2.jpg").write_bytes(b"x" * 2000)
    run_id = db.one("SELECT max(id) AS n FROM runs")["n"]
    assert sweep.slab_check(db, s, run_id) == 0
    assert seen == ["111.jpg"]
    assert '"main": true' in db.one("SELECT slab FROM listings WHERE item_id = '111'")["slab"]


def test_a_known_bare_card_stays_held_while_its_new_photo_waits(env, monkeypatch):
    s, db, _ = env
    s = replace(s, common=replace(s.common, llm_url="http://llm.invalid"))
    monkeypatch.setattr(sweep, "MAX_SLAB_READS", 0)
    db.run("UPDATE listings SET art = ? WHERE item_id = '111'", '{"photo": "111_3.jpg"}')
    db.run(
        "UPDATE listings SET slab = ? WHERE item_id = '111'",
        '{"grader": "NONE", "grade": "", "lang": "", "sure": true, "photo": "", "prompt": 2}',
    )
    run_id = db.one("SELECT max(id) AS n FROM runs")["n"]
    sweep.slab_check(db, s, run_id)
    assert db.one("SELECT deal FROM listings WHERE item_id = '111'")["deal"] == 0


def test_a_good_reread_lifts_the_hold_and_a_failed_one_keeps_it(env, monkeypatch):
    s, db, _ = env
    s = replace(s, common=replace(s.common, llm_url="http://llm.invalid"))
    bare = '{"grader": "NONE", "grade": "", "lang": "", "sure": true, "photo": "", "prompt": 2}'
    db.run("UPDATE listings SET art = ? WHERE item_id = '111'", '{"photo": "111_3.jpg"}')
    db.run("UPDATE listings SET slab = ?, deal = 1 WHERE item_id = '111'", bare)
    (s.photos_dir / "111_3.jpg").write_bytes(b"x" * 2000)
    run_id = db.one("SELECT max(id) AS n FROM runs")["n"]
    monkeypatch.setattr(sweep.slab, "read", lambda *a: None)
    sweep.slab_check(db, s, run_id)
    assert db.one("SELECT deal FROM listings WHERE item_id = '111'")["deal"] == 0
    assert '"hold": true' in db.one("SELECT slab FROM listings WHERE item_id = '111'")["slab"]
    db.run("UPDATE listings SET slab = ?, deal = 1 WHERE item_id = '111'", bare)
    monkeypatch.setattr(
        sweep.slab, "read", lambda *a: {"grader": "PSA", "grade": "10", "lang": "", "sure": True}
    )
    sweep.slab_check(db, s, run_id)
    assert db.one("SELECT deal FROM listings WHERE item_id = '111'")["deal"] == 1


def test_an_unsure_reread_keeps_a_bare_card_held(env, monkeypatch):
    s, db, _ = env
    s = replace(s, common=replace(s.common, llm_url="http://llm.invalid"))
    bare = '{"grader": "NONE", "grade": "", "lang": "", "sure": true, "photo": "", "prompt": 2}'
    db.run("UPDATE listings SET art = ? WHERE item_id = '111'", '{"photo": "111.jpg"}')
    db.run("UPDATE listings SET slab = ?, deal = 1 WHERE item_id = '111'", bare)
    (s.photos_dir / "111.jpg").write_bytes(b"x" * 2000)
    monkeypatch.setattr(
        sweep.slab, "read", lambda *a: {"grader": "NONE", "grade": "", "lang": "", "sure": False}
    )
    run_id = db.one("SELECT max(id) AS n FROM runs")["n"]
    sweep.slab_check(db, s, run_id)
    assert db.one("SELECT deal FROM listings WHERE item_id = '111'")["deal"] == 0
    db.run("UPDATE listings SET deal = 1 WHERE item_id = '111'")  # next sweep's store()
    monkeypatch.setattr(sweep.slab, "read", lambda *a: pytest.fail("cached read re-read"))
    sweep.slab_check(db, s, run_id)
    assert db.one("SELECT deal FROM listings WHERE item_id = '111'")["deal"] == 0


def test_a_slab_titled_a_lower_grade_needs_only_that_grade():
    nine = _parse('{"grader": "PSA", "grade": "9", "sure": true}')
    assert slab.wrong(nine, {}, "g9") == "" and slab.wrong(nine, {}, "g8.5") == ""
    assert slab.wrong(nine, {}, "-") == "slab is PSA 9"  # titled PSA 10
    assert slab.wrong(_parse('{"grader": "PSA", "grade": "8", "sure": true}'), {}, "g9") == (
        "slab is PSA 8"
    )
    assert slab.wrong(_parse('{"grader": "CGC", "grade": "9", "sure": true}'), {}, "g9") == (
        "slab is CGC 9"
    )
