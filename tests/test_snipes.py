"""An auction can qualify below the normal deal floor. Approval always concerns one exact bid."""

import datetime as dt
import json
import re
import sqlite3
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from fieldkit import push
from sleeper import config, ebay_api, gixen, snipes, snipes_web, sweep
from sleeper.db import DB
from sleeper.web import create_app
from test_web import FakeBrowser

URL = "https://sleeper.example"
ITEM = "123456789012"
PATH = "/snipes/" + ITEM
KEY = "fictional-approval-for-testing"
SLAB = {"grader": "PSA", "grade": "10", "sure": True, "lang": "", "foil": None}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    monkeypatch.setenv("SLEEPER_PUBLIC_URL", URL)
    monkeypatch.setenv("APPRISE_URLS", "json://alerts.example")
    monkeypatch.setenv("SLEEPER_LLM_URL", "https://model.example")
    s = replace(
        config.load(),
        ebay_client_id="test",
        ebay_client_secret="test",
        snipes=config.Snipes(
            enabled=True, polling=True, username="test", password="fictional", percent=50
        ),
    )
    assert s.sniping
    db = DB(s.common.db_path)
    w = {"set": "DBS", "who": "Vegito", "q": "vegito psa 10", "max": {"any": 60}}
    wid = db.save_want(w)
    db.put("baseline_done", True)
    for n, price in enumerate([75, 80, 90]):
        db.run(
            "INSERT INTO sold VALUES(?,?,'psa','-',?,?,'Example')",
            str(n),
            wid,
            price,
            dt.date.today().isoformat(),
        )
    item = {
        "legacyItemId": ITEM,
        "title": "PSA 10 Vegito Dragon Ball Super",
        "buyingOptions": ["AUCTION"],
        "currentBidPrice": {"value": "12", "currency": "USD"},
        "bidCount": 2,
        "itemEndDate": (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=22)).isoformat(),
        "image": {"imageUrl": "https://i.ebayimg.com/images/g/abc/s-l225.jpg"},
        "additionalImages": [
            {"imageUrl": f"https://i.ebayimg.com/images/g/{x}/s-l225.jpg"} for x in ("b", "c")
        ],
        "shippingOptions": [{"shippingCost": {"currency": "USD", "value": "5.00"}}],
    }
    calls = []
    notices = []
    monkeypatch.setattr(sweep.notify, "send", lambda *a, **k: notices.append((a, k)) or "sent")
    monkeypatch.setattr(
        sweep.photos, "check", lambda *a: {"verdict": "match", "score": 90, "photo": "main.jpg"}
    )
    monkeypatch.setattr(sweep.photos, "download", lambda _url, dest: dest)
    monkeypatch.setattr(sweep.slab, "read", lambda *_args: SLAB.copy())
    monkeypatch.setattr(
        ebay_api.BrowseAPI,
        "item",
        lambda _self, i, *, zip_code: item if zip_code == snipes.match.US_ZIP else None,
    )

    def schedule(_opts, i, bid, ready):
        if not ready():
            return "stopped"
        calls.append((i, bid))
        return "scheduled"

    monkeypatch.setattr(gixen, "schedule", schedule)

    def run(**kwargs):
        return sweep.run(db, s, browser=lambda: FakeBrowser([ebay_api.row(item)]), **kwargs)

    run()
    client = TestClient(create_app(s, db), base_url=URL)

    def get():
        return dict(db.one("SELECT * FROM snipes WHERE item_id=?", ITEM))

    def post(decision="approve", origin=URL, **args):
        q = get()
        data = {
            "decision": decision,
            "ticket": q["ticket"],
            "bid": f"{q['bid']/100:.2f}",
        }
        return client.post(
            PATH, headers={"origin": origin}, data=data | args, follow_redirects=False
        )

    return SimpleNamespace(
        db=db,
        s=s,
        client=client,
        run=run,
        post=post,
        q=get,
        calls=calls,
        notices=notices,
        item=item,
        w=w,
    )


def test_low_snipe_without_a_deal_and_exact_approval(env):
    e = env
    assert not e.db.one("SELECT deal FROM listings")["deal"]
    assert e.q()["state"] == "review" and e.q()["bid"] == 3398 and e.q()["delivery"] == 500
    assert len(e.notices) == 1 and e.notices[0][0][3] == URL + PATH
    assert e.notices[0][1]["open"] == f"deals/{ITEM}/psa"
    assert "bid $33.98, $38.98 with delivery" in e.notices[0][0][2]
    e.run()
    assert len(e.notices) == 1 and e.q()["notified"]
    assert "Needs approval" in e.client.get("/snipes").text
    assert URL + PATH in e.client.get(f"/deal/{ITEM}/psa").text
    detail = e.client.get(f"/api/v1/deals/{ITEM}/psa").json()
    assert detail["gixen_url"] == URL + PATH and detail["links"][0]["url"] == URL + PATH
    page = e.client.get(PATH)
    photo, approval = page.text.split('<form method="post" action="/snipes/', 1)
    assert 'popovertarget="fk-zoom-listing"' in photo and "s-l1600.jpg" in photo
    assert "popover" not in approval
    assert re.search(r'name="bid"\s+value="33.98"', page.text) and "$38.98" in page.text
    assert "s-l500.jpg" in photo or "/img/" in photo
    assert "Taxes, import charges and onward shipping are extra" in page.text
    assert "no-store" in page.headers["cache-control"]
    assert re.search('name="ticket" value="([^"]+)"', page.text)[1] == e.q()["ticket"]
    assert not e.calls
    assert 'name="key"' not in page.text
    assert e.post(origin="https://other.example").status_code == 403
    assert e.post(origin="null").status_code == 403
    assert e.post(ticket="forged").status_code == 409
    assert not e.calls
    assert e.post(bid="12.49").status_code == 409
    assert e.post().status_code == 303
    assert e.q()["state"] == "scheduled" and e.q()["notified"]
    assert "Scheduled on Gixen" in e.notices[-1][0][1]
    assert e.post().status_code == 409
    e.run()
    assert e.calls == [(ITEM, 3398)] and len(e.notices) == 2
    assert "Approve bid" not in e.client.get(PATH).text
    assert "$38.98" in e.client.get("/snipes").text


@pytest.mark.parametrize("multiplier,bid", [(1, 33.98), (4, 150.48)])
def test_auction_without_ceiling_enters_review_outside_deals(env, multiplier, bid):
    want = env.w.copy()
    del want["max"]
    env.db.save_want(want, 1)
    env.db.run("UPDATE sold SET usd=usd*?", multiplier)
    item = "123456789013"
    env.item["legacyItemId"] = item
    env.notices.clear()
    env.run()
    env.run()

    listing = env.db.one("SELECT cap, deal FROM listings WHERE item_id=?", item)
    assert listing["cap"] is None and not listing["deal"]
    page = env.client.get("/api/v1/watchlist").json()
    (proposal,) = page["snipes"]
    assert proposal["item_id"] == item and proposal["status"]["state"] == "review"
    assert proposal["bid"] == bid and proposal["delivered"] == bid + 5
    assert not page["favourites"] and not page["reserved"] and not env.calls
    assert len(env.notices) == 1 and env.notices[0][0][3] == URL + "/snipes/" + item
    assert "Approve bid" in env.client.get("/snipes/" + item).text

    path = "/api/v1/snipes/" + item
    ticket = env.client.get(path).json()["ticket"]
    decision = {"decision": "approve", "ticket": ticket}
    assert env.client.post(path, headers={"origin": URL}, json=decision).status_code == 200
    assert env.client.post(path, headers={"origin": URL}, json=decision).status_code == 409
    assert env.calls == [(item, round(bid * 100))]


@pytest.mark.parametrize("cap", [-1, float("nan"), float("inf")])
def test_invalid_ceiling_never_falls_back_to_market_limit(env, cap):
    row = dict(env.db.one("SELECT * FROM listings"))
    want = env.db.wants()[0] | {"max": {"any": cap}}
    with env.db.tx() as c:
        market = snipes.snipe_market.read(c, env.s, want, row["star"], env.db.defaults())
    assert snipes.quote(row, want, market) is None


def test_zero_ceiling_rules_out_bid_review(env):
    env.item["shippingOptions"][0]["shippingCost"]["value"] = "0.00"
    env.run()
    assert env.q()["state"] == "review" and env.q()["delivery"] == 0
    env.notices.clear()
    env.db.save_want(env.w | {"max": {"any": 0}}, 1)
    assert not env.client.get("/api/v1" + PATH).json()["market"]["explanation"]
    assert env.post().status_code == 409 and not env.calls
    env.run()
    assert env.q()["state"] == "expired"
    assert not env.client.get("/api/v1/watchlist").json()["snipes"]
    assert not env.notices and not env.calls


def test_closed_by_default(env):
    e = env
    for opts in (
        config.Snipes(),
        replace(e.s.snipes, password=""),
        replace(e.s.snipes, enabled=False),
    ):
        off = replace(e.s, snipes=opts)
        assert not off.sniping
        client = TestClient(create_app(off, e.db), base_url=URL)
        assert client.get(PATH).status_code == 404
        assert client.post(PATH, data={"decision": "approve"}).status_code == 404
        assert not e.calls


@pytest.mark.parametrize("before,after", [("sending", "uncertain"), ("scheduled", "scheduled")])
def test_disabled_sniping_keeps_reservations_and_sends_results(env, before, after):
    off = replace(env.s, snipes=config.Snipes(enabled=False))
    env.db.run("UPDATE snipes SET state=?, updated=updated-310, notified=0", before)
    env.notices.clear()
    client = TestClient(create_app(off, env.db), base_url=URL)
    for _ in range(2):
        sweep.run(env.db, off, browser=lambda: FakeBrowser([ebay_api.row(env.item)]))
    assert env.q()["state"] == after and env.q()["notified"]
    assert [a[1] for a, _ in env.notices] == ["PSA 10 · " + snipes.LABELS[after]]
    assert snipes.LABELS[after] in client.get("/snipes").text
    assert client.get(f"/api/v1/deals/{ITEM}/psa").json()["gixen_url"] == URL + PATH
    page = client.get(PATH).text
    assert "Sniping is off" in page and "$38.98" in page and "Approval key" not in page
    for action in ("release", "approve"):
        data = {"decision": action, "ticket": env.q()["ticket"]}
        assert client.post(PATH, data=data, headers={"origin": URL}).status_code == 405
    assert env.q()["state"] == after and not env.calls


def test_disabled_sniping_finishes_tracking_once_a_stop_is_reported(env):
    off = replace(env.s, snipes=config.Snipes(enabled=False))
    env.db.run("UPDATE snipes SET state='stopped', notified=0")
    assert snipes.tracking(env.db, off)
    sweep.run(env.db, off, browser=lambda: FakeBrowser([]))
    assert env.q()["notified"] and not snipes.tracking(env.db, off)
    client = TestClient(create_app(off, env.db), base_url=URL)
    assert snipes.LABELS["stopped"] in client.get(PATH).text
    assert "Approval key" not in client.get(PATH).text and not env.calls


def test_snipe_pages_put_uncertain_bids_first(env, monkeypatch):
    monkeypatch.setattr(snipes_web, "PER_PAGE", 1)
    env.db.run("""INSERT INTO snipes SELECT '123456789013',2,title,printing,bid,delivery,median,
               sales,ends,revision,'other','uncertain',1,updated,0 FROM snipes""")
    first = env.client.get("/snipes").text
    second = env.client.get("/snipes?p=2").text
    assert snipes.LABELS["uncertain"] in first and PATH not in first
    assert 'href="/snipes?p=2"' in first and 'href="/snipes?p=1"' in second
    assert PATH in second and "Next page" not in second


def test_approval_uses_browser_origin(env):
    def configured(url):
        return replace(env.s, common=replace(env.s.common, public_url=url))

    data = {"decision": "approve", "ticket": env.q()["ticket"], "bid": "33.98"}
    for invalid in ("http://sleeper.example", URL + ":bad", URL + "/other", URL + "?test"):
        assert not configured(invalid).sniping
    port = configured(URL + ":8443")
    assert port.snipe_origin == URL + ":8443"
    client = TestClient(create_app(port, env.db), base_url=URL)
    assert client.post(PATH, headers={"origin": URL}, data=data).status_code == 403
    assert not env.calls
    standard = configured("https://SLEEPER.EXAMPLE:443")
    client = TestClient(create_app(standard, env.db), base_url=URL)
    response = client.post(PATH, headers={"origin": URL}, data=data, follow_redirects=False)
    assert response.status_code == 303 and env.calls == [(ITEM, 3398)]


def test_skip_is_final(env):
    assert env.post("skip").status_code == 303
    env.run()
    assert env.q()["state"] == "skipped" and env.post().status_code == 409
    assert not env.calls


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE listings SET active=0",
        "UPDATE listings SET auction=0",
        "UPDATE listings SET star='g9'",
        "UPDATE listings SET cur='GBP'",
        "UPDATE listings SET gallery=''",
        "UPDATE listings SET ship=NULL",
        "UPDATE listings SET ship=8",
        "UPDATE listings SET usd=34.50",
        "UPDATE listings SET ends='2000-01-01T12:00'",
        "UPDATE listings SET slab=NULL",
        """UPDATE listings SET slab='{"sure":true,"grade":"9","grader":"PSA","lang":""}'""",
        """UPDATE listings SET slab='{"sure":true,"grade":"10","grader":"CGC","lang":""}'""",
        """UPDATE listings SET art='{"verdict":"unclear"}'""",
        "UPDATE wants SET enabled=0",
        "INSERT INTO owned(want_id,grade) VALUES(1,'10')",
        "DELETE FROM sold WHERE item_id='1'",
        "INSERT INTO blocked(item_id,reason) VALUES('123456789012','no')",
    ],
)
def test_stale_approval_rejected(env, change):
    env.db.run(change)
    assert "Approve bid" not in env.client.get(PATH).text
    assert env.post().status_code == 409 and not env.calls


def test_new_quote_replaces_ticket_and_failed_notice_retries(env, monkeypatch):
    old = env.q()["ticket"]
    env.db.save_want(env.w | {"max": {"any": 30}}, 1)
    monkeypatch.setattr(snipes.notify, "send", lambda *a, **k: "failed: test")
    env.run()
    assert env.q()["bid"] == 2427 and not env.q()["notified"]
    assert env.q()["ticket"] != old and env.post(ticket=old).status_code == 409
    monkeypatch.setattr(snipes.notify, "send", lambda *a, **k: "sent")
    env.run(notify_on=False)
    assert not env.q()["notified"]
    env.run()
    assert env.q()["notified"] and not env.calls


@pytest.mark.parametrize(
    "change",
    [
        {"legacyItemId": "123456789099"},
        {"buyingOptions": ["FIXED_PRICE"]},
        {"shippingOptions": []},
        {"additionalImages": [{"imageUrl": "https://i.ebayimg.com/other/s-l225.jpg"}]},
        {"bidCount": None},
        {"title": "Other card"},
        {"currentBidPrice": {"currency": "USD", "convertedFromCurrency": "CAD", "value": "12"}},
        {"currentBidPrice": {"currency": "USD", "value": "35"}},
        {"estimatedAvailabilities": [{"estimatedAvailabilityStatus": "OUT_OF_STOCK"}]},
    ],
)
def test_browse_reread_before_add(env, change):
    env.item.update(change)
    assert env.post().status_code == 303 and env.q()["state"] == "stopped" and not env.calls


def test_only_one_reservation_for_the_same_want_or_printing(env):
    q = env.q()
    env.db.run(
        """INSERT INTO snipes SELECT '123456789013',want_id,title,printing,bid,delivery,median,
               sales,ends,revision,'other','uncertain',0,updated,0 FROM snipes"""
    )
    assert env.post().status_code == 409
    env.db.run("UPDATE snipes SET want_id=2 WHERE ticket='other'")
    assert env.post().status_code == 409
    assert not env.calls
    env.db.run("UPDATE snipes SET state='closed' WHERE ticket='other'")
    assert env.post().status_code == 303 and env.calls == [(ITEM, q["bid"])]


def test_double_tap_and_crash_after_add(env, monkeypatch):
    def uncertain(_opts, _item, _bid, ready):
        assert env.post().status_code == 409
        assert ready()
        assert env.q()["state"] == "sending"
        raise TimeoutError

    monkeypatch.setattr(gixen, "schedule", uncertain)
    assert env.post().status_code == 303
    env.run()
    assert env.q()["state"] == "uncertain" and env.post().status_code == 409
    assert env.post("release").status_code == 409
    env.db.run("UPDATE snipes SET updated=updated-310")
    assert env.post("release").status_code == 303 and env.q()["state"] == "closed"
    assert env.post().status_code == 409


def test_replaced_photos_expire_the_bid_even_with_cached_checks(env):
    env.item["image"]["imageUrl"] = "https://i.ebayimg.com/images/g/different/s-l225.jpg"
    env.run()
    assert env.q()["state"] == "expired"
    assert env.post().status_code == 409 and not env.calls


def test_crash_reserves_the_bid_and_alerts_without_retry(env, monkeypatch):
    env.db.run("UPDATE snipes SET state='sending', updated=updated-310")
    monkeypatch.setattr(snipes.notify, "send", lambda *a, **k: "failed: test")
    env.run()
    assert env.q()["state"] == "uncertain" and not env.q()["notified"]
    monkeypatch.setattr(snipes.notify, "send", lambda *a, **k: "sent")
    env.run()
    assert env.q()["notified"] and not env.calls
    assert env.post().status_code == 409


@pytest.mark.parametrize("before,after", [("checking", "stopped"), ("sending", "uncertain")])
def test_crash_recovery_during_ebay_outage(env, before, after):
    env.db.run("UPDATE snipes SET state=?,updated=updated-310", before)
    assert env.post("release").status_code == 409
    env.notices.clear()

    def offline(notify_on):
        run_id = sweep.run(
            env.db, env.s, browser=lambda: FakeBrowser(None), want_ids=[1], notify_on=notify_on
        )
        assert env.db.one("SELECT status FROM runs WHERE id=?", run_id)["status"] == "failed"

    offline(False)
    assert env.q()["state"] == after and not env.q()["notified"] and not env.notices
    offline(True)
    offline(True)
    assert env.q()["notified"] and not env.calls
    assert [a[1] for a, _ in env.notices] == ["PSA 10 · " + snipes.LABELS[after]]


def test_no_snipe_for_a_newly_owned_want_during_browse(env, monkeypatch):
    def sold(_self, _item, *, zip_code):
        assert zip_code
        env.db.mark_owned(1, "PSA 10")
        return env.item

    monkeypatch.setattr(ebay_api.BrowseAPI, "item", sold)
    env.post()
    assert env.q()["state"] == "stopped" and not env.calls


@pytest.mark.usefixtures("require_chromium")
def test_approval_from_chromium(env):
    """Use the browser's actual form encoding and Origin. Intercept every request offline."""
    from playwright.sync_api import sync_playwright

    review = env.client.get(PATH)
    submitted = []

    def serve(route):
        req = route.request
        if req.url.startswith(URL + "/design/") and req.method == "GET":
            asset = env.client.get(req.url)
            route.fulfill(headers=dict(asset.headers), body=asset.content)
        elif req.url != URL + PATH:
            route.abort()
        elif req.method == "GET":
            route.fulfill(headers=dict(review.headers), body=review.content)
        else:
            submitted.append((req.all_headers(), req.post_data_buffer))
            route.fulfill(content_type="text/plain", body="received")

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(offline=True, java_script_enabled=False)
        page.route("**/*", serve)
        page.goto(URL + PATH)
        assert not page.locator("[name=key]").count()
        assert page.locator("#bid-steps").is_hidden()
        page.get_by_role("button", name="Approve bid").click()
        browser.close()

    assert len(submitted) == 1
    headers, body = submitted[0]
    assert headers.get("origin") == URL
    response = env.client.post(PATH, headers=headers, content=body, follow_redirects=False)
    assert response.status_code == 303 and env.calls == [(ITEM, 3398)]


def test_only_changed_bid_terms_need_another_alert(env):
    original = env.q()
    env.db.run(
        "INSERT INTO sold VALUES('extra',1,'psa','-',80,?,'Example')",
        dt.date.today().isoformat(),
    )
    env.run()
    updated = env.q()
    assert updated["sales"] == 4 and updated["bid"] == original["bid"]
    assert updated["ticket"] != original["ticket"]
    assert env.post(ticket=original["ticket"]).status_code == 409
    env.db.run("UPDATE listings SET slab=NULL")
    snipes.update(env.db, env.s, env.db.one("SELECT last_run FROM listings")["last_run"])
    assert env.q()["state"] == "expired"
    env.run()
    assert env.q()["state"] == "review" and env.q()["ticket"] != updated["ticket"]
    assert len(env.notices) == 1
    env.item["shippingOptions"][0]["shippingCost"]["value"] = "6.00"
    env.run()
    assert env.q()["delivery"] == 600 and len(env.notices) == 2


def test_same_photo_at_different_sizes(env):
    ticket = env.q()["ticket"]
    env.item["image"]["imageUrl"] = "https://i.ebayimg.com/images/g/abc/s-l500.jpg"
    env.run()
    env.item["image"]["imageUrl"] = "https://i.ebayimg.com/images/g/abc/1000x1000.jpg"
    assert env.post(ticket=ticket).status_code == 303
    assert env.calls == [(ITEM, 3398)]


def test_unverified_browser_image_cannot_reuse_a_cached_slab_check(env):
    browser = ebay_api.row(env.item)
    browser.pop("gallery")
    browser.pop("cur")
    browser["img"] = "https://i.ebayimg.com/thumbs/images/g/abc/s-l140.webp"
    run = sweep.run(env.db, env.s, browser=lambda: FakeBrowser([browser]))
    assert env.db.one("SELECT status FROM runs WHERE id=?", run)["status"] == "success"
    env.run()  # Browse returns the original URL again.
    assert env.db.one("SELECT changed_photo FROM listings WHERE item_id=?", ITEM)["changed_photo"]
    assert env.q()["state"] == "expired" and env.post().status_code == 409 and not env.calls


def test_scheduled_reservation_covers_the_whole_auction(env, monkeypatch):
    assert env.post().status_code == 303
    q = env.q()
    end = dt.datetime.fromisoformat(q["ends"])
    clock = SimpleNamespace(time=lambda: q["updated"] + 300)
    monkeypatch.setattr(snipes, "time", clock)
    assert "Release reservation" not in env.client.get(PATH).text
    assert env.post("release").status_code == 409
    clock.time = lambda: end.timestamp() + 59
    assert env.post("release").status_code == 409
    later = end + dt.timedelta(minutes=10)
    env.db.run("UPDATE listings SET ends=?", later.isoformat(timespec="minutes"))
    clock.time = lambda: end.timestamp() + 60
    assert "Release reservation" not in env.client.get(PATH).text
    assert env.post("release").status_code == 409
    with env.db.tx() as c:
        assert snipes.reserved(c)[0] == q["bid"] + q["delivery"]
    clock.time = lambda: later.timestamp() + 60
    assert "Release reservation" in env.client.get(PATH).text
    assert env.post("release", origin="null").status_code == 403
    assert env.post("release").status_code == 303
    assert env.q()["state"] == "closed" and env.post().status_code == 409
    with env.db.tx() as c:
        assert snipes.reserved(c)[0] == 0
    assert env.calls == [(ITEM, 3398)]


@pytest.mark.parametrize("before,after", [(91, 91), (90, 121), (90, 120)])
def test_approval_time_limits(env, monkeypatch, before, after):
    start = env.q()["updated"]
    clock = SimpleNamespace(time=lambda: start)
    monkeypatch.setattr(snipes, "time", clock)
    checks = []

    def schedule(_opts, _item, _bid, ready):
        assert env.client.get(PATH).headers["refresh"] == "5"
        clock.time = lambda: start + before
        return "scheduled" if ready() else "stopped"

    def live(*args):
        checks.append(args)
        clock.time = lambda: start + after
        return True

    monkeypatch.setattr(gixen, "schedule", schedule)
    monkeypatch.setattr(snipes, "live", live)
    assert env.post().status_code == 303
    assert bool(checks) == (before <= 90)
    assert env.q()["state"] == ("scheduled" if before <= 90 and after <= 120 else "stopped")
    assert "refresh" not in env.client.get(PATH).headers


@pytest.mark.parametrize("bad", ["", "50.0", "0", "101"])
def test_invalid_snipe_percentage_disables_only_bidding(env, monkeypatch, bad):
    monkeypatch.setenv("SLEEPER_SNIPE_PERCENT", bad)
    opts = config.Snipes(enabled=True, username="test", password="fictional")
    assert not replace(env.s, snipes=opts).sniping
    assert not config.load().sniping


def test_different_photo_order_on_browse_read(env):
    env.item["additionalImages"].reverse()
    assert env.post().status_code == 303 and env.calls == [(ITEM, 3398)]


def test_changed_main_photo_with_same_gallery(env):
    item = env.item
    item["image"], item["additionalImages"][0] = item["additionalImages"][0], item["image"]
    assert env.post().status_code == 303 and env.q()["state"] == "stopped"
    assert not env.calls


def test_stopped_needs_a_new_sweep_and_fresh_approval(env, monkeypatch):
    ticket = env.q()["ticket"]
    with monkeypatch.context() as patch:
        patch.setattr(snipes, "live", lambda *_args: False)
        patch.setattr(snipes.notify, "send", lambda *a, **k: "failed: test")
        assert env.post(bid="25").status_code == 303
        env.run()
        assert env.q()["state"] == "stopped" and not env.q()["notified"]
    env.run()
    assert env.q()["state"] == "stopped" and env.q()["notified"]
    assert "Stopped before submission" in env.notices[-1][0][1]
    assert env.post(ticket=ticket).status_code == 409
    env.run()
    assert env.q()["state"] == "review" and env.q()["ticket"] != ticket
    assert "Needs approval" in env.notices[-1][0][1]
    assert env.post(ticket=ticket).status_code == 409 and not env.calls
    assert env.post().status_code == 303 and env.calls == [(ITEM, 3398)]


def test_duplicate_wants_with_different_reference_photos(env):
    row = dict(env.db.one("SELECT * FROM listings"))
    want = env.db.wants()[0]
    with env.db.tx() as c:
        market = snipes.snipe_market.read(c, env.s, want, row["star"], env.db.defaults())

    def quoted(w, photo):
        art = {"verdict": "match", "ref": photo}
        return snipes.proposal(env.s, row | {"art": json.dumps(art)}, w, market)

    first = quoted(want, "front.jpg")
    second = quoted(want | {"_id": 2, "family": want["_id"]}, "alternative.jpg")
    assert first["printing"] == second["printing"] == env.q()["printing"]
    assert first["revision"] != second["revision"]


def test_sweep_during_submission_result_alert(env, monkeypatch):
    sent = []
    run = env.db.one("SELECT last_run FROM listings")["last_run"]

    def send(*args, **_kwargs):
        sent.append(args[1])
        if len(sent) == 1:
            assert not env.q()["notified"]
            assert not snipes.tell(env.db, env.s, run_id=run)
        return "sent"

    monkeypatch.setattr(snipes.notify, "send", send)
    assert env.post().status_code == 303
    assert sent == ["PSA 10 · Scheduled on Gixen"]
    assert env.q()["notified"] and not env.q()["notifying_until"]


def test_interrupted_notification_can_be_recovered(env, monkeypatch):
    env.db.run("UPDATE snipes SET state='uncertain',notified=0,notifying_until=100")
    monkeypatch.setattr(snipes, "time", SimpleNamespace(time=lambda: 99))
    assert not snipes.tell(env.db, env.s, item=ITEM)
    monkeypatch.setattr(snipes, "time", SimpleNamespace(time=lambda: 100))
    assert snipes.tell(env.db, env.s, item=ITEM) == ["sent"]
    assert env.q()["notified"] and not env.calls


def test_numbered_and_unnumbered_wants_share_the_reservation(env):
    numbered = snipes.printing(env.w | {"who": "Vegito #12"})
    plain = env.q()["printing"]
    assert snipes.overlaps(numbered, {plain}) and snipes.overlaps(plain, {numbered})
    assert not snipes.overlaps(numbered, {snipes.printing(env.w | {"who": "Vegito #13"})})
    assert not snipes.overlaps(numbered, {snipes.printing(env.w | {"lang": "japanese"})})
    assert not snipes.overlaps(numbered, {snipes.printing(env.w | {"set": "Other"})})
    env.db.run(
        """INSERT INTO snipes SELECT '123456789013',2,title,?,bid,delivery,median,
               sales,ends,revision,'other','scheduled',1,updated,0 FROM snipes""",
        numbered,
    )
    assert "Approve bid" not in env.client.get(PATH).text
    assert env.post().status_code == 409 and not env.calls


@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize("who", ["Vegito DBS #12", "Vegito #12", "Vegito"])
def test_a_set_code_in_one_name_does_not_hide_the_same_card(env, who, held):
    """The want under review is "Vegito DBS #12" here, the other one is spelt each way."""
    env.db.save_want(env.w | {"set": "Dragon Ball", "who": "Vegito DBS #12"}, env.q()["want_id"])
    env.run()
    same = env.w | {"set": "Dragon Ball", "who": who}
    assert env.q()["state"] == "review" and "Approve bid" in env.client.get(PATH).text
    if held:
        env.db.mark_owned(env.db.save_want(same), "PSA 10")
    else:
        env.db.run(
            """INSERT INTO snipes SELECT '123456789013',2,title,?,bid,delivery,median,
                   sales,ends,revision,'other','scheduled',1,updated,0 FROM snipes""",
            snipes.printing(same),
        )
    assert env.post().status_code == 409 and not env.calls


def test_the_same_number_on_another_name_or_printing_is_another_card(env):
    def card(who, **more):
        return snipes.printing(env.w | {"set": "Dragon Ball", "who": who} | more)

    mine = card("Vegito DBS #12")
    for other in ("Vegito #13", "Goku #12", "Goku", "Vegito Foil"):
        assert not snipes.overlaps(mine, {card(other)}), other
    assert not snipes.overlaps(mine, {card("Vegito #12", lang="japanese")})
    # the code in brackets, and one in a want without a number
    assert snipes.overlaps(mine, {card("Vegito (DBS) #12")})
    assert snipes.overlaps(card("Vegito DBS", set="DBS"), {card("Vegito", set="DBS")})


def test_recording_a_win_also_blocks_a_duplicate_want(env):
    other = env.db.save_want(env.w | {"who": "Vegito #12"})
    env.db.mark_owned(other, "PSA 10")
    assert "Approve bid" not in env.client.get(PATH).text
    assert env.post().status_code == 409 and not env.calls
    env.run()
    assert env.q()["state"] == "expired" and len(env.notices) == 1


def test_bad_browse_response_stops_before_submission(env):
    del env.item["shippingOptions"][0]["shippingCost"]["value"]
    assert env.post().status_code == 303
    assert env.q()["state"] == "stopped" and not env.calls
    with env.db.tx() as c:
        assert snipes.reserved(c)[0] == 0


@pytest.mark.parametrize("expires", [False, True])
def test_phone_only_needs_a_registered_device(env, monkeypatch, expires):
    common = replace(env.s.common, apprise_urls="", apns_keep_days=90)
    assert not replace(env.s, common=common).sniping
    phone = replace(
        common, apns_key_id="test", apns_team_id="team", apns_key="fake", apns_topic="test"
    )
    settings = replace(env.s, common=phone)
    assert settings.sniping
    client = TestClient(create_app(settings, env.db), base_url=URL)
    run = env.db.one("SELECT last_run FROM listings")["last_run"]
    data = {"decision": "approve", "ticket": env.q()["ticket"], "bid": "33.98"}
    assert not snipes.candidates(env.db, settings, run, checked=True)
    assert "Approve bid" not in client.get(PATH).text
    response = client.post(PATH, headers={"origin": URL}, data=data, follow_redirects=False)
    assert response.status_code == 409 and not env.calls
    push.register(env.db, "a" * 64, "sandbox", now=0)
    assert not snipes.has_recipient(env.db, settings)
    assert not snipes.candidates(env.db, settings, run, checked=True)
    response = client.post(PATH, headers={"origin": URL}, data=data, follow_redirects=False)
    assert response.status_code == 409 and not env.calls
    assert push.phones(env.db)  # checking approval leaves registration alone
    empty = replace(settings, common=replace(phone, apprise_urls=" , "))
    assert not snipes.has_recipient(env.db, empty)
    forever = replace(settings, common=replace(phone, apns_keep_days=0))
    assert snipes.has_recipient(env.db, forever)
    push.register(env.db, "a" * 64, "sandbox")
    assert ITEM in snipes.candidates(env.db, settings, run, checked=True)
    assert "Approve bid" in client.get(PATH).text

    live = snipes.live

    def refresh_listing(*args):
        valid = live(*args)
        if expires:
            push.register(env.db, "a" * 64, "sandbox", now=0)
        return valid

    monkeypatch.setattr(snipes, "live", refresh_listing)
    response = client.post(PATH, headers={"origin": URL}, data=data, follow_redirects=False)
    assert response.status_code == 303
    assert env.calls == ([] if expires else [(ITEM, 3398)])
    assert env.q()["state"] == ("stopped" if expires else "scheduled")


def test_search_reordering_preserves_only_unchanged_photos(env):
    ticket = env.q()["ticket"]
    env.item["additionalImages"].reverse()
    env.run()
    assert env.q()["ticket"] == ticket and env.q()["state"] == "review"
    assert len(env.notices) == 1
    env.item["additionalImages"].pop()
    env.run()
    assert env.q()["state"] == "expired"
    assert env.post(ticket=ticket).status_code == 409 and not env.calls


def test_deals_and_fresh_alerts_get_gallery_calls_before_snipe_only_rows(env, monkeypatch):
    run = env.db.one("SELECT last_run FROM listings")["last_run"]
    env.db.run("UPDATE listings SET art=NULL")
    scarce, deal = "123456789013", "123456789014"
    for item in (scarce, deal):
        env.db.run(
            """INSERT INTO listings(item_id,kind,want_id,title,usd,star,first_seen,last_seen,last_run,deal)
               SELECT ?,kind,want_id,title,usd,star,first_seen,last_seen,last_run,? FROM listings WHERE item_id=?""",
            item,
            item == deal,
            ITEM,
        )
    assert set(snipes.candidates(env.db, env.s, run, checked=False)) == {ITEM}
    monkeypatch.setattr(sweep, "PHOTO_CALLS", 2)
    monkeypatch.setattr(sweep.fresh, "candidates", lambda *_: {1: [{"item_id": scarce}]})
    monkeypatch.setattr(sweep.photos, "check", lambda *_: {"verdict": "unclear", "score": 20})
    calls = []
    source = SimpleNamespace(item_photos=lambda item: calls.append(item) or [])
    sweep.photo_check(env.db, env.s, source, {1: env.db.wants()[0]}, run)
    assert calls == [deal, scarce]


def test_locked_database_during_final_check_stops_before_add(env, monkeypatch):
    approved = snipes.decide(env.db, env.s, ITEM, env.q()["ticket"], "approve")

    def locked(*_args):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(snipes, "current", locked)
    snipes.submit(env.db, env.s, approved)
    assert env.q()["state"] == "stopped" and not env.calls
    with env.db.tx() as c:
        assert snipes.reserved(c)[0] == 0


def test_crash_before_sending_still_needs_new_approval(env):
    ticket = env.q()["ticket"]
    snipes.decide(env.db, env.s, ITEM, ticket, "approve")
    assert env.q()["state"] == "checking"
    env.db.run("UPDATE snipes SET updated=updated-310")
    env.run()
    assert env.q()["state"] == "stopped" and env.q()["notified"]
    env.run()
    assert env.q()["state"] == "review" and env.q()["ticket"] != ticket
    assert env.post(ticket=ticket).status_code == 409 and not env.calls


def test_watchlist_favourites_are_independent_of_approval(env):
    path = f"/api/v1/watchlist/{ITEM}/psa"
    watch = "/api/v1/watchlist"
    client = env.client
    before = env.q()
    assert client.put(f"{watch}/{ITEM}/raw").status_code == 404
    assert client.put(path, headers={"Origin": "https://elsewhere.example"}).status_code == 403
    assert not client.get(watch).json()["favourites"]
    for _ in range(2):
        assert client.put(path).json() == {"saved": True}
    response = client.get(watch)
    assert before["ticket"] not in response.text
    page = response.json()
    assert page["reserved"] == 0 and page["budget"] is None
    (bid,) = page["snipes"]
    (listing,) = page["favourites"]
    assert bid["bid"] == 33.98 and bid["delivered"] == 38.98
    assert bid["status"] == {"state": "review", "label": "Needs approval", "url": URL + PATH}
    assert listing["snipe"] == bid["status"] and listing["saved"]
    assert client.get(f"/api/v1/deals/{ITEM}/psa").json()["saved"]
    assert client.get("/api/v1/deals?show=all").json()["deals"][0]["snipe"] == bid["status"]
    assert env.q() == before and not env.calls
    assert env.post().status_code == 303
    for _ in range(2):
        assert client.delete(path).json() == {"saved": False}
    page = client.get(watch).json()
    assert not page["favourites"] and page["reserved"] == 38.98
    assert page["snipes"][0]["status"]["label"] == "Snipe set"
    assert env.calls == [(ITEM, 3398)]
    # A listing or its want may disappear, but the reservation is independent.
    env.db.run("DELETE FROM listings")
    assert client.get(watch).json()["snipes"][0]["status"]["url"] == URL + PATH


def test_gixen_poll_and_failures_never_change_reservations(env, monkeypatch):
    from sleeper import watchlist

    results = iter(
        [
            gixen.Snapshot({ITEM: "scheduled", "123456789013": "scheduled"}, False),
            None,
            gixen.Snapshot({}, False),
        ]
    )
    monkeypatch.setattr(gixen, "poll", lambda _: next(results))
    now = env.q()["updated"] + 10
    monkeypatch.setattr(watchlist, "time", SimpleNamespace(time=lambda: now))

    def page():
        watchlist.poll(env.db, env.s)
        return env.client.get("/api/v1/watchlist").json()

    p = page()
    assert len(p["snipes"]) == 2 and p["checked"] and not p["stale"]
    assert p["snipes"][0]["status"]["url"] == watchlist.MY_SNIPES
    assert "bid" not in p["snipes"][0] and "kind" not in p["snipes"][1]
    assert p["reserved"] == 0 and env.q()["state"] == "review"
    assert env.client.get(f"/api/v1/deals/{ITEM}/psa").json()["gixen_url"] == watchlist.MY_SNIPES
    assert page() == p  # no second login
    assert not watchlist.snapshot(
        env.db, replace(env.s, snipes=replace(env.s.snipes, username="different"))
    )
    now += 3599
    assert page() == p
    now += 1
    stale = page()
    assert stale["stale"] and stale["checked"] == p["checked"] and len(stale["snipes"]) == 2
    now += 1800
    assert stale["snipes"][0]["status"]["label"] == "Check Gixen"
    assert page() == stale
    env.db.run("UPDATE snipes SET state='scheduled'")
    now += 1801
    fresh = page()
    assert not fresh["stale"] and len(fresh["snipes"]) == 1
    assert fresh["snipes"][0]["status"]["label"] == "Check Gixen"
    assert fresh["reserved"] == 38.98 and env.q()["state"] == "scheduled"
    assert not env.calls


def test_watchlist_without_approvals_or_credentials(env):
    off = replace(env.s, snipes=config.Snipes(enabled=False))
    client = TestClient(create_app(off, env.db), base_url=URL)
    path = f"/api/v1/watchlist/{ITEM}/psa"
    assert client.put(path).status_code == 200
    env.db.run("UPDATE listings SET active=0, auction=0")
    page = client.get("/api/v1/watchlist").json()
    assert not page["connected"] and not page["snipes"] and not page["approvals"]
    assert not page["favourites"][0]["active"] and not page["favourites"][0]["auction"]
    env.db.run("DELETE FROM listings")
    assert not env.db.all("SELECT * FROM favourites")


def test_poll_only_credentials(monkeypatch):
    from sleeper import watchlist

    monkeypatch.setenv("SLEEPER_AUCTION_USERNAME", "tester")
    monkeypatch.setenv("SLEEPER_AUCTION_PASSWORD", "fixture-password")
    assert not watchlist.connected(config.load())
    monkeypatch.setenv("SLEEPER_AUCTION_POLL", "1")
    settings = config.load()
    assert watchlist.connected(settings) and not settings.sniping
    assert "fixture-password" not in repr(settings)
    monkeypatch.setenv("SLEEPER_GIXEN_USERNAME", "other")
    assert not watchlist.connected(config.load())


def test_bad_end_does_not_break_watchlist_or_offer_a_bid(env):
    env.db.run("UPDATE snipes SET ends='not a date'")
    page = env.client.get(f"/snipes?review={ITEM}").text
    assert "End unknown" in page and "Review bid" not in page and "Skip auction" in page
    assert env.client.get("/api/v1" + PATH).status_code == 409
    assert not env.client.get("/api/v1/watchlist").json()["snipes"]
    assert env.client.get("/api/v1/deals?show=all").status_code == 200


def test_phone_review_and_approval(env):
    path = "/api/v1" + PATH
    response = env.client.get(path)
    q = response.json()
    assert response.headers["Cache-Control"] == "no-store"
    assert q["item_id"] == ITEM and q["ticket"] == env.q()["ticket"]
    assert q["bid"] == 33.98 and q["delivery"] == 5 and q["delivered"] == 38.98
    assert q["last_bid"] == 12 and q["sales"] == 3 and q["median"] == 80
    assert q["budget"] is None and q["reserved"] == 0 and not q["reason"]
    assert q["image_full"].endswith("/s-l1600.jpg")
    assert dt.datetime.fromisoformat(q["ends"]).tzinfo
    assert KEY not in response.text and "revision" not in q and not env.calls

    body = {"decision": "approve", "ticket": q["ticket"]}
    headers = {"Origin": URL}
    for origin in ({}, {"Origin": "https://other.example"}, {"Origin": "http://sleeper.example"}):
        assert env.client.post(path, json=body, headers=origin).status_code == 403
    for change, status in [
        ({"ticket": "old"}, 409),
        ({"decision": "release"}, 400),
        ({"bid": "12.49"}, 409),
        ({"bid": ""}, 409),
        ({"bid": 23.55}, 422),
        ({"bid": None}, 422),
        ({"decision": 1}, 422),
    ]:
        refused = env.client.post(path, headers=headers, json=body | change)
        assert refused.status_code == status and refused.json()["error"]
        assert KEY not in refused.text and q["ticket"] not in refused.text
    for malformed in ([body], body | {"key": [KEY]}):
        invalid = env.client.post(path, headers=headers, json=malformed)
        assert invalid.status_code == 422 and KEY not in invalid.text
    assert not env.calls and env.q()["state"] == "review"
    # Older clients send the obsolete key and no amount to approve the suggestion.
    response = env.client.post(path, headers=headers, json=body | {"key": KEY})
    assert response.json() == {"state": "checking"}
    result = env.client.get(path).json()
    assert result["ticket"] is None and result["state"] == "scheduled"
    assert result["reserved"] == 38.98
    env.db.run("DELETE FROM listings")
    result = env.client.get(path).json()
    assert result["state"] == "scheduled" and not result["image"] and result["last_bid"] is None
    assert env.client.post(path, headers=headers, json=body).status_code == 409
    assert env.post().status_code == 409 and env.calls == [(ITEM, 3398)]


def test_phone_refusal_and_skip(env):
    path = "/api/v1" + PATH
    env.db.run("UPDATE listings SET active=0")
    q = env.client.get(path).json()
    assert "inactive" in q["reason"]
    body = {"decision": "approve", "ticket": q["ticket"]}
    headers = {"Origin": URL}
    refused = env.client.post(path, headers=headers, json=body)
    assert refused.status_code == 409 and "changed" in refused.json()["error"]
    body["decision"] = "skip"
    assert env.client.post(path, headers=headers, json=body).json() == {"state": "skipped"}
    assert env.client.get(path).json()["ticket"] is None
    assert env.q()["state"] == "skipped" and not env.calls


def test_phone_review_disabled(env):
    s = replace(env.s, snipes=replace(env.s.snipes, enabled=False))
    client = TestClient(create_app(s, env.db), base_url=URL)
    path = "/api/v1" + PATH
    body = {"decision": "approve", "ticket": env.q()["ticket"]}
    assert client.get(path).status_code == 404
    assert client.post(path, json=body, headers={"Origin": URL}).status_code in (404, 405)
    assert not env.calls
