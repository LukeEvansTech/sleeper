"""A sweep keeps each live listing's photo on the volume, and pages and the phone load that copy."""

# pylint: disable=missing-function-docstring  # the test names say it
import os

from sleeper import config, pictures, slab_art, sweep
from test_enlarge import (  # noqa: F401  pylint: disable=unused-import
    IMG,
    FakeBrowser,
    fixture_env,
    row,
)


def test_a_sweep_keeps_a_photo_once_and_pages_load_the_kept_copy(env, monkeypatch):
    db, client, _run = env
    asked = []

    def download(url, img_dir):
        asked.append(url)
        (img_dir / "abc.jpg").write_bytes(b"jpeg")
        return "abc.jpg"

    assert db.one("SELECT pic FROM listings WHERE item_id = '111'")["pic"] == ""  # offline so far
    monkeypatch.setattr(pictures.images, "download", download)
    img_dir = config.load().img_dir
    assert pictures.keep(db, img_dir) == 1  # only the listing with an http photo
    assert asked == ["https://i.ebayimg.com/images/g/x/s-l500.jpg"]
    assert pictures.keep(db, img_dir) == 0  # kept once, never asked for again
    shown = client.get("/api/v1/deals?show=all").json()["deals"]
    listing = next(d for d in shown if d["image"] == "/img/abc.jpg")
    assert listing["image_full"] == "https://i.ebayimg.com/images/g/x/s-l1600.jpg"
    cards = client.get("/?show=all&view=cards").text
    assert 'src="/img/abc.jpg"' in cards and listing["image_full"] in cards
    assert 'src="/img/abc.jpg"' in client.get("/?show=all").text
    got = client.get("/img/abc.jpg")
    assert got.status_code == 200 and "immutable" in got.headers["cache-control"]
    # a seller's new photo is not shown as the old one
    db.run("UPDATE listings SET img = ? WHERE item_id = '111'", IMG.replace("/x/", "/y/"))
    sweep.run(db, config.load(), browser=lambda: FakeBrowser([row("111", IMG)]))
    assert asked[-1] == "https://i.ebayimg.com/images/g/x/s-l500.jpg" and len(asked) == 2


def test_an_outage_stops_the_downloads_so_the_alerts_are_not_held(env, monkeypatch):
    db, _client, _run = env
    db.run("UPDATE listings SET img = ?", IMG)  # three live listings, all with a photo to fetch
    asked = []
    monkeypatch.setattr(pictures, "MISSES", 2)
    monkeypatch.setattr(pictures.images, "download", lambda url, _dir: asked.append(url) or "")
    assert pictures.keep(db, config.load().img_dir) == 0 and len(asked) == 2
    monkeypatch.setattr(pictures, "SECONDS", -1.0)  # out of time before the first
    assert pictures.keep(db, config.load().img_dir) == 0 and len(asked) == 2


def test_a_listing_with_no_kept_photo_loads_ebays():
    assert (
        pictures.url({"img": IMG, "pic": ""}, 300) == "https://i.ebayimg.com/images/g/x/s-l300.jpg"
    )
    assert pictures.url({"img": "", "pic": ""}) == ""


def test_a_listing_long_gone_loses_its_photo_and_one_still_shown_keeps_it(env):
    db, _client, _run = env
    img_dir = config.load().img_dir
    for name in ("live.jpg", "ended.jpg", "old.jpg", "orphan.jpg", "fresh.jpg"):
        (img_dir / name).write_bytes(b"jpeg")
        if name != "fresh.jpg":  # a file just written is left for its row to arrive
            os.utime(img_dir / name, (0, 0))
    db.run("UPDATE listings SET pic = 'live.jpg' WHERE item_id = '111'")
    db.run("UPDATE listings SET pic = 'ended.jpg', active = 0 WHERE item_id = '222'")
    db.run(
        "UPDATE listings SET pic = 'old.jpg', active = 0, last_seen = '2026-01-01T00:00:00' "
        "WHERE item_id = '333'"
    )
    assert pictures.size(img_dir) == 20
    assert pictures.prune(db, img_dir) == 2
    assert sorted(f.name for f in img_dir.iterdir()) == ["ended.jpg", "fresh.jpg", "live.jpg"]
    assert db.one("SELECT pic FROM listings WHERE item_id = '333'")["pic"] == ""


def test_a_card_art_is_served_small_and_made_again_when_the_art_changes(env):
    from PIL import Image  # pylint: disable=import-outside-toplevel

    _db, client, _run = env
    s = config.load()
    art = s.refs_dir / "ZZX_001.png"
    Image.new("RGB", (1500, 2100), "purple").save(art)
    got = client.get("/small/ZZX_001.png")
    assert got.status_code == 200 and got.headers["content-type"] == "image/jpeg"
    assert len(got.content) < art.stat().st_size or len(got.content) < 20_000
    small = s.common.data_dir / "small" / "ZZX_001.png.jpg"
    assert max(Image.open(small).size) == 600
    Image.new("RGB", (300, 420), "green").save(art)
    os.utime(art, (small.stat().st_mtime + 5,) * 2)
    client.get("/small/ZZX_001.png")
    assert max(Image.open(small).size) == 420
    assert client.get("/small/none.png").status_code == 404
    assert client.get("/small/..%2Fsleeper.db").status_code == 404


def test_a_slab_is_drawn_for_a_known_want_grade_and_art_only(env):
    import io  # pylint: disable=import-outside-toplevel

    from PIL import Image  # pylint: disable=import-outside-toplevel

    db, client, _run = env
    want = db.wants()[0]
    db.save_want({k: v for k, v in want.items() if k[0] != "_"} | {"who": "Pokémon ★"}, want["_id"])
    refs = config.load().refs_dir
    Image.new("RGB", (300, 420), "green").save(refs / "ZZX_001.png")
    (refs / "bad.png").write_bytes(b"x")
    base = f"/slab/{want['_id']}"
    got = client.get(f"{base}/8.5/ZZX_001.png")
    assert got.status_code == 200 and got.headers["content-type"] == "image/jpeg"
    drawn = Image.open(io.BytesIO(got.content)).convert("RGB")
    assert drawn.size == (750, 1050)
    red, green, blue = drawn.getpixel((375, 630))  # the card, under the label
    assert green > 100 > red and green > blue
    for path in (
        f"{base}/11/ZZX_001.png",
        f"{base}/10/none.png",
        f"{base}/10/bad.png",
        "/slab/99999/10/ZZX_001.png",
        f"{base}/10/..%2Fsleeper.db",
    ):
        assert client.get(path).status_code == 404, path


def test_a_name_on_a_slab_never_reaches_the_grade():
    from PIL import ImageFont  # pylint: disable=import-outside-toplevel

    font = ImageFont.load_default(40)
    for name in ("Mewtwo WOTC Promo 3", "W" * 60, "Summon: Bahamut FIN #356 Borderless", "Mew"):
        lines = slab_art._lines(name, font, 440)  # pylint: disable=protected-access
        assert 1 <= len(lines) <= 2 and max(map(font.getlength, lines)) <= 440, lines


def test_a_sideways_card_is_drawn_whole_and_stars_stay_on_the_label(tmp_path):
    import io  # pylint: disable=import-outside-toplevel

    from PIL import Image  # pylint: disable=import-outside-toplevel

    wide = Image.new("RGB", (420, 300), "green")
    wide.paste("red", (0, 0, 60, 300))
    wide.save(tmp_path / "wide.png")
    drawn = Image.open(io.BytesIO(slab_art.draw(tmp_path / "wide.png", "Edward", "10") or b""))
    foot = drawn.convert("RGB").getpixel((375, 990))  # the left edge of the card, now at the foot
    assert isinstance(foot, tuple) and foot[0] > 200 > 60 > foot[1]
    stars = slab_art._plain("Edward Elric · 012 SR★★")  # pylint: disable=protected-access
    assert stars == "EDWARD ELRIC 012 SR**"


def test_browse_adds_a_gallery_after_a_browser_search(env):
    db, _client, first = env
    assert db.one("SELECT gallery FROM listings WHERE item_id='111'")["gallery"] == ""
    listing = row("111", IMG.replace("s-l140", "s-l225")) | {"gallery": '["photo"]'}
    run = sweep.run(db, config.load(), browser=lambda: FakeBrowser([listing]))
    assert db.one("SELECT status FROM runs WHERE id=?", run)["status"] == "success"
    found = db.one("SELECT last_run, gallery, changed_photo FROM listings WHERE item_id='111'")
    assert first < run == found["last_run"]
    assert found["gallery"] == listing["gallery"] and not found["changed_photo"]


def test_a_deal_keeps_every_photo_byte_for_byte_and_the_phone_gets_them(env, monkeypatch):
    import io  # pylint: disable=import-outside-toplevel
    import json  # pylint: disable=import-outside-toplevel

    from PIL import Image  # pylint: disable=import-outside-toplevel

    db, client, _run = env
    img_dir = config.load().img_dir
    photo = io.BytesIO()
    Image.new("RGB", (1600, 1200), "red").save(photo, "JPEG", quality=97)
    urls = [
        IMG.replace("s-l500", "s-l1600"),
        IMG.replace("/x/", "/z/").replace("s-l500", "s-l1600"),
    ]
    sent = {urls[0]: photo.getvalue(), urls[1]: photo.getvalue() + b"\0"}
    monkeypatch.setattr(pictures.images, "fetch", lambda url: sent[url])
    db.run("UPDATE listings SET deal = 0")
    db.run("UPDATE listings SET deal = 1, gallery = ? WHERE item_id = '111'", json.dumps(urls))
    deal = client.get("/api/v1/deals/111/psa").json()
    assert deal["gallery"] == urls  # not kept yet: eBay's own
    assert pictures.keep_galleries(db, img_dir) == 1
    assert pictures.keep_galleries(db, img_dir) == 0  # kept once
    names = json.loads(
        db.one("SELECT gallery_pics FROM listings WHERE item_id = '111'")["gallery_pics"]
    )
    assert [(img_dir / n).read_bytes() for n in names] == [sent[u] for u in urls]  # untouched
    assert client.get("/api/v1/deals/111/psa").json()["gallery"] == [f"/img/{n}" for n in names]
    run = sweep.run(db, config.load(), browser=lambda: FakeBrowser([row("111", IMG)]))
    assert db.one("SELECT status FROM runs WHERE id=?", run)["status"] == "success"
    kept = db.one("SELECT * FROM listings WHERE item_id = '111'")
    assert kept["last_run"] == run and not kept["changed_photo"]
    assert json.loads(kept["gallery"]) == urls and json.loads(kept["gallery_pics"]) == names
    page = client.get("/deal/111/psa").text
    assert "All 2 photos, full size" in page and f'src="/img/{names[1]}"' in page
    # a photo that cannot be fetched leaves the listing to a later sweep, whole
    db.run(
        "UPDATE listings SET deal = 1, gallery = ? WHERE item_id = '222'",
        json.dumps(["https://x/y"]),
    )
    monkeypatch.setattr(pictures.images, "fetch", lambda url: b"not a photo")
    assert pictures.keep_galleries(db, img_dir) == 0
    assert db.one("SELECT gallery_pics FROM listings WHERE item_id = '222'")["gallery_pics"] == ""
    # gone a week, its photos go too
    db.run(
        "UPDATE listings SET active = 0, last_seen = '2026-01-01T00:00:00' WHERE item_id = '111'"
    )
    for n in names:
        os.utime(img_dir / n, (0, 0))
    pictures.prune(db, img_dir)
    assert not any((img_dir / n).exists() for n in names)


def test_a_photo_that_is_not_a_jpeg_is_kept_as_one_and_time_runs_out_between_photos(
    env, monkeypatch
):
    import io  # pylint: disable=import-outside-toplevel
    import json  # pylint: disable=import-outside-toplevel

    from PIL import Image  # pylint: disable=import-outside-toplevel

    db, _client, _run = env
    img_dir = config.load().img_dir
    png = io.BytesIO()
    Image.new("RGB", (40, 30), "blue").save(png, "PNG")
    monkeypatch.setattr(pictures.images, "fetch", lambda url: png.getvalue())
    name = pictures.full("https://i.ebayimg.com/images/g/p/s-l1600.jpg", img_dir)
    assert (img_dir / name).read_bytes()[:3] == b"\xff\xd8\xff"
    db.run(
        "UPDATE listings SET deal = 1, gallery = ? WHERE item_id = '111'", json.dumps(["a", "b"])
    )
    clock = iter([0.0, 0.0, 0.0, 999.0, 999.0])
    monkeypatch.setattr(pictures.time, "monotonic", lambda: next(clock))
    assert pictures.keep_galleries(db, img_dir) == 0  # cut off after the first photo
    assert db.one("SELECT gallery_pics FROM listings WHERE item_id = '111'")["gallery_pics"] == ""
