"""Daily summary: what it picks, the email it builds, and when it moves on."""

import html
import re
import smtplib
import time
import urllib.parse

import pytest
from fastapi.testclient import TestClient
from fieldkit import pages
from sleeper import config, summary, sweep
from sleeper.db import DB
from sleeper.web import create_app

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 200


class FakeSMTP:
    sent: list = []
    fail = False
    refused: dict = {}

    def __init__(self, host, *_args, **_kw):
        self.host = host

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def ehlo(self):
        return None

    def has_extn(self, _name):
        return False

    def send_message(self, msg):
        if FakeSMTP.fail:
            raise smtplib.SMTPRecipientsRefused({})
        FakeSMTP.sent.append(msg)
        return FakeSMTP.refused


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    monkeypatch.setenv("SLEEPER_PUBLIC_URL", "https://sleeper.example")
    monkeypatch.setenv("SLEEPER_SMTP_HOST", "smtp.example")
    monkeypatch.setenv("SLEEPER_MAIL_FROM", "noreply@example.com")
    monkeypatch.setenv("SLEEPER_SUMMARY_TO", "luke@example.com")
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(summary, "_thumb", lambda url: JPEG)
    monkeypatch.setattr(sweep.notify, "send", lambda *a, **k: "sent")
    FakeSMTP.sent, FakeSMTP.fail, FakeSMTP.refused = [], False, {}
    s = config.load()
    db = DB(s.common.db_path)
    client = TestClient(create_app(s, db), base_url="https://sleeper.example")
    client.post(
        "/api/import",
        json={
            "wants": [{"set": "DBS", "who": "Vegito", "q": "vegito psa 10", "max": {"any": 1150}}]
        },
    )
    return s, db, client


def row(item_id, price, text_extra=""):
    return {
        "id": item_id,
        "title": "PSA 10 Vegito BT7-118 SPR Dragon Ball Super",
        "price": f"${price}.00",
        "text": f"PSA 10 Vegito BT7-118 SPR ${price}.00 +$5.64 delivery {text_extra}",
        "img": f"https://i.ebayimg.com/images/g/{item_id}/s-l140.jpg",
    }


class Browser:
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


def sweep_with(db, s, rows):
    return sweep.run(db, s, browser=lambda: Browser(rows))


def baseline(db, s, rows):
    """The first sweep, then a summary start point after it (as in a long-running install)."""
    run = sweep_with(db, s, rows)
    db.put(summary.LAST_RUN, run)


def test_summary_emails_new_deals_with_photos_and_moves_on(env):
    s, db, client = env
    baseline(db, s, [row("1", 700)])
    sweep_with(db, s, [row("1", 700), row("2", 650, "3 bids 45m left")])
    page = client.get("/summary")
    assert page.status_code == 200 and "luke@example.com daily at 08:30, next in" in page.text
    assert '<iframe src="/summary/next"' in page.text  # the page frames the next mail itself
    nxt = client.get("/summary/next")
    assert nxt.status_code == 200 and "1 new deal" in nxt.text
    assert "Auctions ending in the next 24 hours" in nxt.text and '<base target="_top"' in nxt.text
    assert "i.ebayimg.com" in nxt.text and "cid:" not in nxt.text and 'src="icon"' not in nxt.text

    assert client.post("/summary/send").status_code == 200  # follows the redirect
    msg = FakeSMTP.sent[-1]
    assert msg["Subject"] == "Sleeper: 1 new deal (1 graded)"
    assert msg["To"] == "luke@example.com" and "noreply@example.com" in msg["From"]
    assert msg["Message-ID"].endswith("@example.com>") and msg["Date"]
    html = msg.get_body(("html",)).get_content()
    assert "cid:" in html and "/open?to=%2Fdeal%2F2%2Fpsa&amp;phone=deals%2F2%2Fpsa" in html
    assert "max bid $1,144.36" in html
    images = [p for p in msg.walk() if p.get_content_type() == "image/jpeg"]
    assert images and all(p["Content-ID"] for p in images)
    assert "https://sleeper.example/deal/2/psa" in msg.get_body(("plain",)).get_content()
    kept = client.get("/api/v1/notifications").json()["items"]  # the mail is in the history
    assert [(i["title"], i["link"]) for i in kept if i["title"] == msg["Subject"]] == [
        (msg["Subject"], "https://sleeper.example/summary/last")
    ]

    # no sweep since: the next summary says so
    client.post("/summary/send")
    assert FakeSMTP.sent[-1]["Subject"].startswith("Sleeper: wants not checked")


def test_failed_send_keeps_the_deals_for_next_time(env):
    s, db, client = env
    baseline(db, s, [row("1", 700)])
    sweep_with(db, s, [row("1", 700), row("2", 650)])
    FakeSMTP.fail = True
    assert summary.run(db, s, lambda g, img: ("<p>x</p>", "x")).startswith("failed")
    assert db.get(summary.LAST_RUN, None) == 1
    FakeSMTP.fail = False
    client.post("/summary/send")
    assert FakeSMTP.sent[-1]["Subject"] == "Sleeper: 1 new deal (1 graded)"


def test_compact_mail_keeps_its_last_listing_and_the_web_copy_keeps_photos(env, monkeypatch):
    s, db, client = env
    baseline(db, s, [row("1", 700)])
    sweep_with(db, s, [row("1", 700), row("2", 650)])
    # Keep the fixture small and exercise the threshold in the real mail renderer.
    monkeypatch.setattr(summary.mail, "CLIPPED", 1)
    preview = client.get("/summary").text
    assert "compact rows" in preview and f"{summary.MAX_CARDS} listings per section" in preview
    assert client.post("/summary/send").status_code == 200
    sent = FakeSMTP.sent[-1]
    html = sent.get_body(("html",)).get_content()
    assert "Compact view" in html and "1 item" in html
    assert "/open?to=%2Fdeal%2F2%2Fpsa&amp;phone=deals%2F2%2Fpsa" in html
    assert "https://sleeper.example/deal/2/psa" in sent.get_body(("plain",)).get_content()
    kept = client.get("/summary/last").text
    assert "Compact view" not in kept and "i.ebayimg.com" in kept


def test_summary_off_without_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    for k in ("SLEEPER_SMTP_HOST", "SLEEPER_MAIL_FROM", "SLEEPER_SUMMARY_TO"):
        monkeypatch.delenv(k, raising=False)
    s = config.load()
    client = TestClient(create_app(s, DB(s.common.db_path)), base_url="http://localhost")
    page = client.get("/summary")
    assert page.status_code == 200 and "The daily email is off" in page.text
    assert client.post("/summary/send").status_code == 409


def test_running_sweeps_and_photo_mismatches_are_left_out(env):
    s, db, _ = env
    baseline(db, s, [row("1", 700)])
    sweep_with(db, s, [row("1", 700), row("2", 650), row("3", 640)])
    db.run("UPDATE listings SET art = ? WHERE item_id = '3'", '{"verdict": "differs"}')
    running = db.run("INSERT INTO runs (status) VALUES ('running')")
    g = summary.gather(db, s)
    assert [r["item_id"] for r in g["new_graded"]] == ["2"]
    assert g["last_run"] < running


def test_a_mail_never_reads_as_no_news_when_the_wants_were_not_checked(env):
    s, db, client = env
    full, card = "schedule", "one card"
    for before, why in (
        ((), "No sweeps ran since the last summary."),
        (
            (("success", card), ("success", "new slab"), ("success", "some cards")),
            "No full sweep ran since the last summary.",
        ),
        (
            (("failed", full), ("interrupted", "manual"), ("success", card)),
            "No full sweep could read eBay since the last summary.",
        ),
        ((("failed", full), ("partial", full)), ""),
    ):
        db.run("DELETE FROM runs")
        db.put(summary.LAST_RUN, 0)
        for run in before:
            db.run("INSERT INTO runs (status, trigger) VALUES (?, ?)", *run)
        g = summary.gather(db, s)
        assert g["unread"] == why
        assert ("wants not checked" in summary.subject(g)) is bool(why)
        client.post("/summary/send")
        for kind in ("html", "plain"):
            body = FakeSMTP.sent[-1].get_body((kind,)).get_content()
            assert why in body and "had a problem" not in body
            assert ("no new deals" in body.lower()) is not bool(why)


def test_a_card_swept_by_hand_is_not_a_check_of_the_wants(env):
    s, db, client = env
    baseline(db, s, [])
    asked = []
    want = db.wants()[0]["_id"]
    with pytest.MonkeyPatch.context() as m:
        m.setattr(sweep, "run", lambda *_a, **k: asked.append((k["trigger"], k["want_ids"])))
        client.post(f"/wants/{want}/sweep")
        for _ in range(100):
            if asked:
                break
            time.sleep(0.02)
    assert asked == [("one card", [want])]
    sweep.run(db, s, trigger="one card", browser=lambda: Browser([row("7", 5000)]))
    client.post("/summary/send")
    subject = FakeSMTP.sent[-1]["Subject"]
    assert "wants not checked" in subject and "1 other new listing" in subject


def test_first_window_survives_a_failed_send(env):
    s, db, client = env
    sweep_with(db, s, [row("1", 700)])
    sweep_with(db, s, [row("1", 700), row("2", 650)])
    FakeSMTP.fail = True
    client.post("/summary/send")
    first = db.get(summary.FIRST_FROM, None)
    assert first is not None and db.get(summary.LAST_RUN, None) is None
    FakeSMTP.fail = False
    client.post("/summary/send")
    assert db.get(summary.FIRST_FROM, None) == first  # unchanged by the retry
    assert FakeSMTP.sent[-1]["Subject"].startswith("Sleeper: 2 new deals")


def test_photo_downloads_stop_when_the_cdn_is_down(env, monkeypatch):
    s, db, _ = env
    baseline(db, s, [row("1", 700)])
    sweep_with(db, s, [row(str(i), 600 + i) for i in range(2, 12)])
    calls = []
    monkeypatch.setattr(summary, "_thumb", lambda url: calls.append(url) or None)
    assert summary.run(db, s, lambda g, img: ("<p>x</p>", "x")) == "sent"
    assert len(calls) == 3


@pytest.mark.usefixtures("env")
def test_summary_needs_an_absolute_public_url(monkeypatch):
    assert config.load().common.mail_on
    monkeypatch.setenv("SLEEPER_PUBLIC_URL", "")
    assert not config.load().common.mail_on


def test_sent_email_has_a_web_copy_and_ended_auctions_drop_out(env):
    s, db, client = env
    assert client.get("/summary/last").status_code == 404
    baseline(db, s, [row("1", 700)])
    sweep_with(db, s, [row("1", 700), row("2", 650, "3 bids 45m left"), row("3", 640)])
    db.run("UPDATE listings SET ends = '2000-01-01T00:00' WHERE item_id = '2'")
    client.post("/summary/send")
    assert FakeSMTP.sent[-1]["Subject"] == "Sleeper: 1 new deal (1 graded)"
    web = client.get("/summary/last")
    assert web.status_code == 200 and "i.ebayimg.com" in web.text and "cid:" not in web.text


def test_a_sweep_that_never_ends_fails_the_summary_loudly(env, monkeypatch):
    s, db, _ = env
    monkeypatch.setattr(summary, "_settled", lambda *_a, **_k: None)
    assert summary.run(db, s, lambda g, img: ("x", "x")).startswith("failed")
    assert "failed" in db.get("summary_last_result", "")


def test_a_partly_refused_send_is_not_a_success(env):
    s, db, _ = env
    baseline(db, s, [row("1", 700)])
    sweep_with(db, s, [row("1", 700), row("2", 650)])
    FakeSMTP.refused = {"b@example.com": (550, b"no such user")}
    assert summary.run(db, s, lambda g, img: ("x", "x")).startswith("failed")
    assert db.get(summary.LAST_RUN, None) == 1


def test_new_listings_over_the_ceiling_are_listed_too(env):
    s, db, client = env
    baseline(db, s, [row("1", 700)])
    sweep_with(db, s, [row("1", 700), row("2", 650), row("3", 2000)])
    g = summary.gather(db, s)
    assert [r["item_id"] for r in g["new_graded"]] == ["2"]
    assert [r["item_id"] for r in g["new_other"]] == ["3"]  # over the $1,150 ceiling: no alert
    client.post("/summary/send")
    msg = FakeSMTP.sent[-1]
    assert msg["Subject"] == "Sleeper: 1 new deal (1 graded), 1 other new listings"
    page = msg.get_body(("html",)).get_content()
    assert "/open?to=%2Fdeal%2F3%2Fpsa&amp;phone=deals%2F3%2Fpsa" in page
    assert "not deals" in msg.get_body(("plain",)).get_content()


def test_the_mail_has_one_button_that_opens_deals_and_records_nothing(env):
    s, db, client = env
    baseline(db, s, [row("1", 700)])
    sweep_with(db, s, [row("1", 700), row("2", 650)])
    page = client.get("/summary/next").text
    assert page.count("Open in Sleeper") == 1 and "/mail/" not in page and "Open deal" in page
    path = html.unescape(re.search(r'href="https://sleeper\.example(/open\?[^"]*)"', page).group(1))
    # A previous app visit on any phone cannot decide which device opens the mail.
    for app in (None, "0.9.1", "0.10.0"):
        if app:
            client.get("/api/v1/status", headers={"User-Agent": f"Sleeper/{app} (1; iOS 27.2)"})
        phone = client.get(path, headers={"User-Agent": "iPhone"}, follow_redirects=False)
        assert phone.headers["location"] == "/?fk_open=deals"
    assert 'href="sleeper://open?path=deals"' in client.get("/?fk_open=deals").text
    desk = client.get(path, headers={"User-Agent": "Macintosh"}, follow_redirects=False)
    assert desk.headers["location"] == "/" and not db.blocked()
    assert client.get("/open?to=//evil.example&phone=deals").status_code == 400


def test_each_deal_in_the_mail_opens_that_deal_in_the_app_or_on_the_web(env):
    s, db, client = env
    baseline(db, s, [row("1", 700)])
    sweep_with(db, s, [row("1", 700), row("2", 650)])
    page = client.get("/summary/next").text
    assert "sleeper.example/deal/" not in page  # the phone app does not claim the page's address
    found = re.search(r'href="https://sleeper\.example(/open\?to=%2Fdeal[^"]*)"', page)
    path = html.unescape(found.group(1))
    assert path == "/open?to=%2Fdeal%2F2%2Fpsa&phone=deals%2F2%2Fpsa"
    desk = client.get(path, headers={"User-Agent": "Macintosh"}, follow_redirects=False)
    assert desk.headers["location"] == "/deal/2/psa"
    phone = client.get(path, headers={"User-Agent": "iPhone"})
    assert phone.status_code == 200 and "sleeper://open?path=deals" in phone.text


def test_a_block_link_in_a_mail_already_sent_still_works_and_undo_puts_it_back(env):
    s, db, client = env
    baseline(db, s, [row("1", 700)])
    sweep_with(db, s, [row("1", 700), row("2", 650)])
    link = pages.mail_link(db, s.common, "/mail/block", item="2", kind="psa")
    path = link.removeprefix("https://sleeper.example")
    person = {"sec-fetch-mode": "navigate", "sec-fetch-dest": "document", "sec-fetch-user": "?1"}
    person["sec-fetch-site"] = "none"

    asked = client.get(path)  # a scanner or a preview: the page offers a button, nothing recorded
    assert asked.status_code == 200 and "2" not in db.blocked()
    done = client.get(path, headers=person)
    assert "Blocked" in done.text and db.blocked() == {"2"}
    assert db.one("SELECT active FROM listings WHERE item_id = '2'")["active"] == 0
    client.get(path, headers=person)  # pressed again: still one block
    assert db.one("SELECT count(*) AS n FROM blocked")["n"] == 1
    assert (
        client.get(path.replace("item=2", "item=1"), headers=person).status_code == 400
    )  # unsigned

    stale = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', done.text))
    client.post(
        "/deal/2/psa/block", data={"reason": "again"}, headers={"Origin": "https://sleeper.example"}
    )
    old = client.post(
        "/mail/block", data=stale | {"undo": "1"}, headers={"Origin": "https://sleeper.example"}
    )
    assert "Left as it is" in old.text and db.blocked() == {"2"}  # a later block is not this Undo's
    db.run("DELETE FROM blocked")
    db.run("UPDATE listings SET active = 1 WHERE item_id = '2'")
    done = client.get(path, headers=person)
    form = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', done.text))
    back = client.post(
        "/mail/block", data=form | {"undo": "1"}, headers={"Origin": "https://sleeper.example"}
    )
    assert "Put back" in back.text and not db.blocked()
    assert db.one("SELECT active FROM listings WHERE item_id = '2'")["active"] == 1


def test_an_undo_leaves_a_later_block_that_got_the_same_row(env):
    s, db, client = env
    baseline(db, s, [row("1", 700)])
    path = pages.mail_link(db, s.common, "/mail/block", item="1", kind="psa")
    path = path.removeprefix("https://sleeper.example")
    here = {"Origin": "https://sleeper.example"}

    def undo(page):
        form = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', page.text))
        return client.post("/mail/block", data=form | {"undo": "1"}, headers=here).text

    first = client.post(
        "/mail/block",
        data=dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(path).query)),
        headers=here,
    )
    assert "Put back" in undo(first)
    client.post("/deal/1/psa/block", data={"reason": "again"}, headers=here)
    db.run("UPDATE blocked SET created = '2099-01-01 00:00:00'")  # later than the first
    assert db.one("SELECT rowid AS n FROM blocked")["n"] == 1  # the number the first one had
    assert "Left as it is" in undo(first) and db.blocked() == {"1"}
    assert db.one("SELECT active FROM listings WHERE item_id = '1'")["active"] == 0


def test_an_unsent_mail_sends_one_quiet_alert_until_one_goes_out(env, monkeypatch):
    s, db, _ = env
    told, mails = [], []
    monkeypatch.setattr(summary.notify, "send", lambda *a, **_k: told.append(a[1:3]) or "sent")
    monkeypatch.setattr(summary, "send", lambda *_a: mails.pop(0))

    def mail(answer):
        mails[:] = [answer]
        return summary.run(db, s, lambda g, img: ("x", "x"))

    mail("failed: refused")
    mail("failed: refused")
    after = "No more alerts about this until a mail has worked."
    assert told == [("Problem: the mail failed", f"Reason: refused. {after}")]
    assert mail("sent") == "sent" and len(told) == 1
    # a sweep that never ends stops the mail before it is tried: that says so too
    monkeypatch.setattr(summary, "_settled", lambda *_a: None)
    mail("unused")
    mail("unused")
    assert told[1:] == [
        ("Problem: the mail failed", f"Reason: a sweep ran for over an hour. {after}")
    ]
