"""Every card picture opens larger on a click; a row without one stays as it was."""

import json

import pytest
from fastapi.testclient import TestClient
from sleeper import config, sweep
from sleeper.db import DB
from sleeper.pictures import sized as ebay_img
from sleeper.web import create_app

IMG = "https://i.ebayimg.com/images/g/x/s-l140.jpg"
BIG = "https://i.ebayimg.com/images/g/x/s-l1600.jpg"
SELLER = "https://i.ebayimg.com/images/g/x/s-l500.jpg"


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


def row(item_id, img):
    text = f"PSA 10 Vegito BT7-118 SPR $500.00 +$5.64 delivery {item_id}"
    return {"id": item_id, "title": "PSA 10 Vegito", "price": "$500.00", "text": text, "img": img}


@pytest.fixture(name="env")
def fixture_env(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    monkeypatch.setenv("SLEEPER_PUBLIC_URL", "https://sleeper.example")
    monkeypatch.setattr(sweep.notify, "send", lambda *a, **k: "sent")
    s = config.load()
    db = DB(s.common.db_path)
    c = TestClient(create_app(s, db), base_url="https://sleeper.example")
    c.put("/api/refs/a.jpg", content=b"x" * 2000)
    wants = [{"set": "DBS", "who": "Vegito", "q": "v", "refs": ["a.jpg"], "max": {"any": 900}}]
    c.post("/api/import", json={"wants": wants})
    rows = [row("111", IMG), row("222", ""), row("333", "data:image/gif;base64,R0lG")]
    run = sweep.run(db, s, browser=lambda: FakeBrowser(rows))
    return db, c, run


def zoom(item_id):
    return (
        f'<button class="zoom" type="button" popovertarget="fk-zoom-deal-{item_id}-psa" '
        'aria-label="Enlarge Vegito"><img class="thumb" loading="lazy" '
        'src="https://i.ebayimg.com/images/g/x/s-l300.jpg" alt="Vegito"></button>'
    )


def listing_pictures(page):
    assert zoom("111") in page
    assert page.count('id="fk-zoom-deal-111-psa" popover') == 1
    assert f'<img class="zoom-full" loading="lazy" src="{BIG}" alt="Vegito">' in page
    assert "fk-zoom-deal-222" not in page  # no picture: nothing drawn
    assert "fk-zoom-deal-333" not in page  # not an http address: the plain picture as before
    assert '<img class="thumb" loading="lazy" src="data:image/gif;base64,R0lG" alt="">' in page


def test_listing_tables_open_the_listing_photo_at_eBays_largest_size(env):
    db, client, run = env
    listing_pictures(client.get("/?show=all").text)
    listing_pictures(client.get(f"/run/{run}").text)
    db.run("UPDATE listings SET deal = 1")
    for item_id in ("111", "222", "333"):
        db.run(
            "INSERT INTO outcomes (item_id, status, ended_at, checked_at, first_checked_at) "
            "VALUES (?, 'sold', '2026-12-01', '2026-12-01', '2026-12-01')",
            item_id,
        )
    listing_pictures(client.get("/ended").text)


def phone_picture(client, query):
    deals = client.get(f"/api/v1/deals?{query}").json()["deals"]
    return next((d["image"], d["image_full"]) for d in deals if d["item_id"] == "111")


def test_deals_draws_official_art_only_where_the_photo_matched(env):
    db, client, _ = env
    want = db.one("SELECT want_id FROM listings WHERE item_id = '111'")["want_id"]
    slab = f"/slab/{want}/10/a.jpg"
    small = f'src="{slab}"'
    for art, shown in (
        ({"verdict": "match", "ref": "a.jpg"}, True),
        ({"verdict": "match", "ref": "gone.jpg"}, False),
        ({"verdict": "match", "ref": None}, False),
        ({"verdict": "unclear", "ref": "a.jpg"}, True),
        ({"verdict": "differs", "ref": "a.jpg"}, False),
    ):
        db.run("UPDATE listings SET art = ? WHERE item_id = '111'", json.dumps(art))
        for view in ("table", "cards"):
            page = client.get(f"/?show=all&view={view}").text
            loupe, listings = page.split("</fk-loupe>")
            assert (small in loupe, small in listings) == (shown, shown), (art, view)
            assert BIG in listings  # the seller's photo is still what a click opens
        assert phone_picture(client, "show=all") == (slab if shown else SELLER, BIG), art
        assert phone_picture(client, f"show=all&want={want}") == (SELLER, BIG), art
        assert "s-l300.jpg" in client.get(f"/?show=all&want={want}&view=table").text
    # a label read that found a bare card, held or not, or another grade: no slab is drawn
    sure = {"sure": True, "lang": ""}
    db.run("UPDATE listings SET art = ?", json.dumps({"verdict": "match", "ref": "a.jpg"}))
    for read, drawn in (
        (sure | {"grader": "PSA", "grade": "10"}, True),
        ({"failed": 1}, True),
        ({"pending": True}, True),
        ({"hold": True}, False),
        (sure | {"grader": "NONE", "grade": ""}, False),
        ({"failed": 1, "hold": True}, False),
        (sure | {"grader": "PSA", "grade": "9"}, False),
    ):
        db.run("UPDATE listings SET slab = ? WHERE item_id = '111'", json.dumps(read))
        assert phone_picture(client, "show=all")[0] == (slab if drawn else SELLER), read
    db.run("UPDATE listings SET slab = NULL")
    db.run(
        "UPDATE listings SET star = 'g9', slab = ?",
        json.dumps(sure | {"grader": "PSA", "grade": "10"}),
    )
    assert phone_picture(client, "show=all")[0] == SELLER
    db.run("UPDATE listings SET slab = NULL")
    # a lower grade says so; a raw copy has no slab, and an unclear photo of one is not replaced
    db.run("UPDATE listings SET star = 'g8.5s2' WHERE item_id = '111'")
    db.run("UPDATE listings SET art = ?", json.dumps({"verdict": "match", "ref": "a.jpg"}))
    assert phone_picture(client, "show=all")[0] == f"/slab/{want}/8.5/a.jpg"
    db.run("UPDATE listings SET star = 'g9.5' WHERE item_id = '111'")
    assert phone_picture(client, "show=all")[0] == SELLER
    db.run("UPDATE listings SET star = '-', kind = 'raw' WHERE item_id = '111'")
    assert phone_picture(client, "show=all")[0] == "/small/a.jpg"
    db.run("UPDATE listings SET art = ?", json.dumps({"verdict": "unclear", "ref": "a.jpg"}))
    assert phone_picture(client, "show=all")[0] == SELLER
    db.run("UPDATE listings SET kind = 'psa' WHERE item_id = '111'")
    # a match that no longer holds: the photo changed, the art is unticked, or belongs to another want
    db.run("UPDATE listings SET art = ?", json.dumps({"verdict": "match", "ref": "a.jpg"}))
    assert small in client.get("/?show=all").text
    db.run("UPDATE listings SET changed_photo = 1")
    assert small not in client.get("/?show=all").text
    db.run("UPDATE listings SET changed_photo = 0")
    spec = db.wants()[0]
    for change in ({"skip": ["a.jpg"]}, {"refs": ["b.jpg"]}):
        db.save_want({k: v for k, v in spec.items() if k[0] != "_"} | change, want)
        assert small not in client.get("/?show=all").text, change


def test_a_deal_pages_other_listings_open_larger(env):
    _, client, _ = env
    page = client.get("/deal/222/psa").text
    assert zoom("111") in page and "fk-zoom-deal-222" not in page


def test_a_deal_pages_photo_and_art_are_medium_and_open_larger(env):
    _, client, _ = env
    page = client.get("/deal/111/psa").text
    assert (
        '<button class="zoom" type="button" popovertarget="fk-zoom-photo" aria-label="Enlarge Listing photo">'
        '<img class="medium" loading="lazy" src="https://i.ebayimg.com/images/g/x/s-l500.jpg" alt="Listing photo">'
    ) in page
    assert f'<img class="zoom-full" loading="lazy" src="{BIG}" alt="Listing photo">' in page
    assert '<img class="medium" loading="lazy" src="/refs/a.jpg" alt="Official art">' in page
    assert '<img class="zoom-full" loading="lazy" src="/refs/a.jpg" alt="Official art">' in page
    assert 'popovertarget="fk-zoom-art-1"' in page and 'width="280"' not in page


@pytest.mark.usefixtures("require_chromium")
def test_arrows_cycle_only_the_open_listings_photos(env):
    from playwright.sync_api import sync_playwright

    db, client, _ = env
    photos = ["front.jpg", "back.jpg", "corner.jpg"]
    db.run("UPDATE listings SET gallery_pics = ? WHERE item_id = '111'", json.dumps(photos))
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(offline=True)
        page.set_content(client.get("/deal/111/psa").text)
        enlarged = page.locator(":popover-open .zoom-full")
        page.get_by_role("button", name="Enlarge Listing photo").click()
        assert enlarged.get_attribute("src") == BIG
        for key, name in [
            ("ArrowRight", "back.jpg"),
            ("ArrowLeft", "front.jpg"),
            ("ArrowLeft", "corner.jpg"),
            ("ArrowRight", "front.jpg"),
        ]:
            page.keyboard.press(key)
            assert enlarged.get_attribute("src") == f"/img/{name}"
        page.keyboard.press("Escape")
        page.keyboard.press("ArrowRight")
        assert enlarged.count() == 0

        page.get_by_role("button", name="Enlarge Photo 3 of 3").click()
        page.keyboard.press("ArrowLeft")
        assert enlarged.get_attribute("src") == "/img/back.jpg"
        page.keyboard.press("Escape")
        page.get_by_role("button", name="Enlarge Official art").click()
        page.keyboard.press("ArrowRight")
        assert enlarged.get_attribute("src") == "/refs/a.jpg"

        # A match on the second photo, before the gallery has been cached.
        urls = [f"https://example.org/{name}" for name in photos]
        db.run(
            "UPDATE listings SET art = ?, gallery = ?, gallery_pics = '' WHERE item_id = '111'",
            json.dumps({"photo": "111_1.jpg"}),
            json.dumps(urls),
        )
        page.set_content(client.get("/deal/111/psa").text)
        page.get_by_role("button", name="Enlarge Listing photo").click()
        assert enlarged.get_attribute("src") == "/photos/111_1.jpg"
        page.keyboard.press("ArrowRight")
        assert enlarged.get_attribute("src") == urls[2]
        browser.close()


@pytest.mark.usefixtures("require_chromium")
def test_a_click_on_an_enlarged_photo_zooms_in_on_that_corner(env):
    from playwright.sync_api import sync_playwright

    db, client, _ = env
    db.run("UPDATE listings SET gallery_pics = ? WHERE item_id = '111'", '["a.jpg", "b.jpg"]')
    card = '<svg xmlns="http://www.w3.org/2000/svg" width="900" height="1600"/>'
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1000, "height": 800})
        page.set_default_timeout(5000)

        def serve(route):
            if route.request.resource_type == "image":
                route.fulfill(body=card, content_type="image/svg+xml")
                return
            got = client.get(route.request.url)
            route.fulfill(body=got.content, content_type=got.headers["content-type"])

        page.route("**/*", serve)
        page.goto("https://sleeper.example/deal/111/psa")
        page.get_by_role("button", name="Enlarge Photo 1 of 2").click()
        photo = page.locator(":popover-open .zoom-out")
        photo.wait_for()  # The lazy image gives the button its width.
        whole = photo.bounding_box()
        corner = {"x": whole["width"] - 5, "y": whole["height"] - 5}
        photo.click(position=corner)
        assert photo.get_attribute("aria-pressed") == "true"  # still open, and larger
        zoomed = photo.bounding_box()
        assert zoomed["width"] == pytest.approx(3 * whole["width"], abs=3)
        frame = page.locator(":popover-open").bounding_box()
        for start, size in (("x", "width"), ("y", "height")):  # the corner clicked is in view
            assert zoomed[start] + zoomed[size] == pytest.approx(frame[start] + frame[size], abs=3)

        page.mouse.move(500, 400)
        page.mouse.down()
        page.mouse.move(560, 500, steps=4)
        page.mouse.up()
        assert photo.get_attribute("aria-pressed") == "true"  # a drag moves it, no more
        assert photo.bounding_box()["y"] == pytest.approx(zoomed["y"] + 100, abs=3)

        page.keyboard.press("ArrowRight")
        assert photo.get_attribute("aria-label") == "Zoom in on Photo 2 of 2"
        assert photo.get_attribute("aria-pressed") == "false"  # the next photo opens whole
        page.keyboard.press("Escape")
        assert photo.count() == 0
        browser.close()


def test_the_edit_pages_art_is_medium_and_opens_larger(env):
    _, client, _ = env
    page = client.get("/wants/1").text
    assert (
        '<button class="zoom" type="button" popovertarget="fk-zoom-art" '
        'aria-label="Enlarge Official art for Vegito"><img class="medium" loading="lazy" '
        'src="/refs/a.jpg" alt="Official art for Vegito"></button>'
    ) in page
    assert (
        '<img class="zoom-full" loading="lazy" src="/refs/a.jpg" alt="Official art for Vegito">'
        in page
    )
    assert 'width="160"' not in page


def test_a_wants_listings_header_picture_opens_the_art(env):
    db, client, _ = env
    page = client.get("/?want=1&show=all").text
    assert (
        '<button class="zoom" type="button" popovertarget="fk-zoom-want-art" '
        'aria-label="Enlarge Vegito, the card this want looks for">'
    ) in page
    assert page.count('id="fk-zoom-want-art" popover') == 1
    scar = db.save_want({"set": "FMA", "who": "Scar", "q": "s"})
    bare = client.get(f"/?want={scar}&show=all").text
    assert "fk-zoom-want-art" not in bare and '<div class="side">' not in bare


def test_an_owned_cards_picture_opens_larger_and_one_without_stays_plain(env):
    db, client, _ = env
    scar = db.save_want({"set": "FMA", "who": "Scar", "q": "s"})
    client.post("/wants/1/owned", data={"grade": "PSA 10"})
    client.post(f"/wants/{scar}/owned", data={"grade": "PSA 10"})
    page = client.get("/owned").text
    assert (
        '<button class="zoom" type="button" popovertarget="fk-zoom-own-1" '
        'aria-label="Enlarge Vegito"><img class="thumb" loading="lazy" src="/small/a.jpg" alt="Vegito"></button>'
    ) in page
    assert '<img class="zoom-full" loading="lazy" src="/refs/a.jpg" alt="Vegito">' in page
    grid = client.get("/owned?view=cards").text
    assert (
        '<img loading="lazy" src="/small/a.jpg" alt="Vegito">' in grid
        and '<img class="zoom-full" loading="lazy" src="/refs/a.jpg" alt="Vegito">' in grid
    )
    assert f"fk-zoom-own-{scar}" not in page and "Scar" in page


@pytest.mark.parametrize(
    ("src", "size", "want"),
    [
        (IMG, 1600, BIG),
        (BIG, 1600, BIG),
        ("https://example.com/card.jpg", 1600, "https://example.com/card.jpg"),
        ("", 1600, ""),
    ],
)
def test_ebay_img_changes_only_ebays_size_token(src, size, want):
    assert ebay_img(src, size) == want


def test_a_picture_is_kept_by_the_browser_and_checked_not_sent_again(env):
    _db, client, _run = env  # the fixture has put a.jpg in refs
    first = client.get("/refs/a.jpg")
    assert first.status_code == 200 and "private, max-age=86400" in first.headers["cache-control"]
    again = client.get("/refs/a.jpg", headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304 and not again.content
    assert client.get("/refs/none.jpg").status_code == 404
    assert client.get("/photos/none.jpg").status_code == 404
