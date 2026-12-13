"""A sweep keeps each live listing's photo on the volume, and pages and the phone load that copy."""

# pylint: disable=missing-function-docstring  # the test names say it
import os

from sleeper import config, pictures, sweep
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
    assert "/img/abc.jpg" in [d["image"] for d in shown]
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
