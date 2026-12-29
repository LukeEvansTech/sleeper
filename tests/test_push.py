"""Alerts on the phone app: the device routes, the alerts' pushes, push-test and the phone fixture."""

# pylint: disable=redefined-outer-name  # pytest fixtures are injected by name
import functools
import json
import re
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from fieldkit import push
from sleeper import __main__ as cli
from sleeper import config, sweep
from sleeper.db import DB
from sleeper.web import create_app
from test_web import FakeBrowser

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "phone" / "push_deal.json"
OURS = "https://sleeper.example"
URLS = "pover://user@token"
TOKEN = "ab" * 32
# An invented card, so the fixture the phone team reads names nothing real.
WANT = {"set": "ZQX", "who": "Mossling", "q": "mossling psa 10", "max": {"any": 1150}}
ROW = {
    "id": "111",
    "title": "PSA 10 Mossling ZQX-042 SPR",
    "price": "$700.00",
    "text": "PSA 10 Mossling ZQX-042 SPR $700.00 +$5.64 delivery 3 bids 35m left",
    "img": "https://i.ebayimg.com/images/g/x/s-l140.jpg",
}
ROWS2 = [ROW, {**ROW, "id": "222", "price": "$650.00"}, {**ROW, "id": "333", "price": "$660.00"}]


class Apple:
    """Apple's push service as a mock transport: records each request, answers ``status``."""

    def __init__(self, status=200):
        self.status, self.requests = status, []

    def __call__(self, request):
        self.requests.append(request)
        body = {} if self.status == 200 else {"reason": "BadTopic"}
        return httpx.Response(self.status, json=body)

    def sent(self):
        return [
            (json.loads(r.content), r.headers.get("apns-collapse-id"), r.headers["apns-priority"])
            for r in self.requests
        ]


def build(tmp_path, monkeypatch, apns=True):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    monkeypatch.setenv("SLEEPER_PUBLIC_URL", OURS)
    monkeypatch.setenv("APPRISE_URLS", URLS)
    monkeypatch.setenv("SLEEPER_ALERT_INDIVIDUAL", "1")
    for name in ("APNS_KEY_ID", "APNS_TEAM_ID", "APNS_TOPIC", "APNS_PRIVATE_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("APNS_PRIVATE_KEY_B64", raising=False)
    if apns:
        key = ec.generate_private_key(ec.SECP256R1())
        pem = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode()
        monkeypatch.setenv("APNS_KEY_ID", "KEY1234567")
        monkeypatch.setenv("APNS_TEAM_ID", "TEAM123456")
        monkeypatch.setenv("APNS_TOPIC", "com.example.sleeper")
        monkeypatch.setenv("APNS_PRIVATE_KEY", pem)
    push.reset()
    s = config.load()
    db = DB(s.common.db_path)
    return s, db, TestClient(create_app(s, db), base_url=OURS)


def apple_answers(monkeypatch, status=200):
    apple = Apple(status)
    real = push.send
    monkeypatch.setattr(push, "send", functools.partial(real, transport=httpx.MockTransport(apple)))
    return apple


def pushover(monkeypatch, answer="sent"):
    """The channels answer ``answer``; each call's (urls, title, body, link, button, priority)."""
    sent = []
    monkeypatch.setattr(sweep.notify, "_apprise", lambda *a: sent.append(a) or answer)
    return sent


def devices(db):
    with db.tx() as c:
        c.executescript(push.SCHEMA)  # made by the first registration; refused ones make none
    return [dict(x) for x in db.all("SELECT token, environment FROM fk_devices")]


def sweeps(s, db, client):
    client.post("/api/import", json={"wants": [WANT], "pop": {"fetched": "2026-11-04", "rows": []}})
    run1 = sweep.run(db, s, browser=lambda: FakeBrowser([ROW]))
    run2 = sweep.run(db, s, browser=lambda: FakeBrowser(ROWS2))
    return run1, run2


# 1. The image carries what the push extra needs.


def test_the_requirements_install_the_push_extra():
    assert "fieldkit[web,push] @" in (ROOT / "requirements.in").read_text()
    pins = (ROOT / "requirements.txt").read_text()
    assert "\nh2==" in pins and "\ncryptography==" in pins


# 2. Device routes.


def test_a_phone_registers_and_forgets_its_device(tmp_path, monkeypatch):
    _, db, client = build(tmp_path, monkeypatch)
    r = client.put(f"/api/v1/devices/{TOKEN}", json={"environment": "sandbox"})
    assert r.status_code == 204
    assert devices(db) == [{"token": TOKEN, "environment": "sandbox"}]
    assert client.delete(f"/api/v1/devices/{TOKEN}").status_code == 204
    assert not devices(db)


def test_a_bad_device_token_or_environment_is_refused_as_json(tmp_path, monkeypatch):
    _, db, client = build(tmp_path, monkeypatch)
    r = client.put("/api/v1/devices/nothex", json={"environment": "production"})
    assert r.status_code == 400 and "hexadecimal" in r.json()["error"]
    r = client.put(f"/api/v1/devices/{TOKEN}", json={"environment": "elsewhere"})
    assert r.status_code == 400 and "error" in r.json()
    assert not devices(db)


def test_another_site_cannot_register_a_device(tmp_path, monkeypatch):
    _, db, client = build(tmp_path, monkeypatch)
    r = client.put(
        f"/api/v1/devices/{TOKEN}",
        json={"environment": "production"},
        headers={"origin": "https://evil.example", "sec-fetch-site": "cross-site"},
    )
    assert r.status_code == 403
    assert not devices(db)


# 3. Each alert on the phones, from the one send that also reaches the channels.


def test_each_pushover_alert_goes_to_the_phones_with_the_same_words(tmp_path, monkeypatch):
    s, db, client = build(tmp_path, monkeypatch)
    sent = pushover(monkeypatch)
    apple = apple_answers(monkeypatch)
    client.put(f"/api/v1/devices/{TOKEN}", json={"environment": "production"})
    run1, run2 = sweeps(s, db, client)
    phones = apple.sent()
    assert [(p["aps"]["alert"]["title"], p["aps"]["alert"]["body"]) for p, _, _ in phones] == [
        a[1:3] for a in sent
    ]
    baseline, deal, rest = phones
    # an alert about several deals opens the phone's Deals list
    assert baseline[0]["open"] == "deals" and baseline[1] is None
    assert deal[0]["open"] == "deals/222/psa" and deal[1] == "222/psa"
    assert rest[0]["open"] == "deals" and rest[1] is None
    # Pushover's priority is normal for every alert, so the phone's is too.
    assert {p[2] for p in phones} == {"10"}
    assert all("interruption-level" not in p[0]["aps"] for p in phones)
    # The open path is the phone API's deal route.
    for p in phones:
        assert client.get(f"/api/v1/{p[0]['open']}").status_code == 200
    assert apple.requests[1].url.path == f"/3/device/{TOKEN}"
    for run in (run1, run2):
        assert db.one("SELECT status FROM runs WHERE id = ?", run)["status"] == "success"
    # Each alert is in the history once, with the path the phone opens.
    kept = client.get("/api/v1/notifications").json()
    assert kept["total"] == 3
    assert [(i["title"], i["open"]) for i in kept["items"]] == [
        (a[1], "deals/222/psa" if a is sent[1] else "deals") for a in reversed(sent)
    ]


def test_the_test_alert_reaches_the_phones_once(tmp_path, monkeypatch):
    _, _, client = build(tmp_path, monkeypatch)
    pushover(monkeypatch)
    apple = apple_answers(monkeypatch)
    client.put(f"/api/v1/devices/{TOKEN}", json={"environment": "production"})
    assert client.post("/ops/test-alert").text == "sent"
    assert [p["aps"]["alert"]["title"] for p, _, _ in apple.sent()] == ["sleeper test alert"]
    kept = client.get("/api/v1/notifications").json()
    assert kept["total"] == 1 and kept["items"][0]["open"] == "deals"
    page = client.get("/notifications").text  # the shared page, the last tab and marked as current
    assert "sleeper test alert" in page
    assert re.search(
        r'href="/notifications"[^>]*aria-current="page"|aria-current="page"[^>]*href="/notifications"',
        page,
    )


def test_an_alert_the_channels_refused_is_not_marked_sent_though_the_phone_took_it(
    tmp_path, monkeypatch
):
    s, db, client = build(tmp_path, monkeypatch)
    sent = pushover(monkeypatch, "failed: a channel refused the message")
    apple = apple_answers(monkeypatch)
    client.put(f"/api/v1/devices/{TOKEN}", json={"environment": "production"})
    db.put("baseline_done", True)  # so the sweeps send a deal's own alert and the rest
    run1, _ = sweeps(s, db, client)
    assert len(apple.requests) == len(sent) == 3
    assert db.one("SELECT count(*) AS n FROM alerts")["n"] == 0
    assert "failed" in db.one("SELECT alerts FROM runs WHERE id = ?", run1)["alerts"]


def test_with_apns_unset_nothing_reaches_apple_and_pushover_is_unchanged(tmp_path, monkeypatch):
    s, db, client = build(tmp_path, monkeypatch, apns=False)
    sent = pushover(monkeypatch)
    apple = apple_answers(monkeypatch)
    client.put(f"/api/v1/devices/{TOKEN}", json={"environment": "production"})
    run1, run2 = sweeps(s, db, client)
    assert not apple.requests
    assert sent == [
        (
            URLS,
            "sleeper is watching: 1 deals live now",
            "From now on each new deal gets its own alert.",
            f"{OURS}/run/{run1}",
            "Open deals",
            0,
        ),
        (
            URLS,
            "GOOD: Mossling PSA 10 $656",
            sent[1][2],  # wording pinned in test_alert_wording
            f"{OURS}/deal/222/psa",
            "Open deal",
            0,
        ),
        (
            URLS,
            "Card deals: 1 more",
            "good: Mossling PSA 10 $666",
            f"{OURS}/run/{run2}",
            "Open all deals",
            0,
        ),
    ]


@pytest.mark.parametrize("how", ["raises", "refused", "unreachable"])
def test_a_failed_push_never_fails_the_sweep_or_the_pushover_send(tmp_path, monkeypatch, how):
    s, db, client = build(tmp_path, monkeypatch)
    sent = pushover(monkeypatch)
    client.put(f"/api/v1/devices/{TOKEN}", json={"environment": "production"})
    if how == "raises":

        def boom(*_a, **_k):
            raise RuntimeError("apple down")

        monkeypatch.setattr(push, "send", boom)
    elif how == "refused":
        apple_answers(monkeypatch, status=403)
    else:

        def unreachable(request):
            raise httpx.ConnectError("no route", request=request)

        monkeypatch.setattr(
            push, "send", functools.partial(push.send, transport=httpx.MockTransport(unreachable))
        )
    run1, run2 = sweeps(s, db, client)
    assert len(sent) == 3
    for run in (run1, run2):
        row = db.one("SELECT status, alerts FROM runs WHERE id = ?", run)
        assert row["status"] == "success" and "failed" not in (row["alerts"] or "")
    assert db.one("SELECT count(*) AS n FROM alerts")["n"] == 3


# 4. push-test, push-forget and accounts.


def test_push_test_when_the_last_phone_expires(tmp_path, monkeypatch, capsys):
    _, db, _ = build(tmp_path, monkeypatch)
    apple = apple_answers(monkeypatch)
    push.register(db, TOKEN, "production", now=0)
    assert cli.main(["push-test"]) == 0
    assert "No devices registered." in capsys.readouterr().out
    assert not push.phones(db)
    assert not apple.requests


def test_push_test_with_no_devices(tmp_path, monkeypatch, capsys):
    build(tmp_path, monkeypatch)
    assert cli.main(["push-test"]) == 0
    assert capsys.readouterr().out.strip() == "No devices registered."


@pytest.mark.parametrize("status,code", [(200, 0), (403, 1)])
def test_push_test_reports_each_device(tmp_path, monkeypatch, capsys, status, code):
    _, db, _ = build(tmp_path, monkeypatch)
    push.register(db, TOKEN, "production")
    apple = apple_answers(monkeypatch, status)
    assert cli.main(["push-test"]) == code
    out = capsys.readouterr().out
    assert out.startswith(TOKEN[:8]) and TOKEN not in out
    body = json.loads(apple.requests[0].content)
    assert body["aps"]["alert"] == {"title": "Test alert", "body": "Sleeper can reach this phone."}


def test_push_test_with_apns_unset_fails_when_a_device_waits(tmp_path, monkeypatch, capsys):
    _, db, _ = build(tmp_path, monkeypatch, apns=False)
    push.register(db, TOKEN, "production")
    assert cli.main(["push-test"]) == 1
    assert "push is off" in capsys.readouterr().out


def test_push_forget_removes_the_one_phone_that_fits(tmp_path, monkeypatch, capsys):
    _, db, _ = build(tmp_path, monkeypatch)
    twin, other = TOKEN[:8] + "ef" * 28, "cd" * 32
    for token in (TOKEN, twin, other):
        push.register(db, token, "production")
    kept = {TOKEN, twin, other}
    for device, why in (
        (TOKEN[:8], "2 phones start with that"),
        ("ffff", "no phone starts with that"),
        ("", "no device given"),
    ):
        assert cli.main(["push-forget", device]) == 1
        assert why in capsys.readouterr().out
        assert {d["token"] for d in devices(db)} == kept
    assert cli.main(["push-forget", other[:8]]) == 0
    assert capsys.readouterr().out.strip() == "removed"
    assert {d["token"] for d in devices(db)} == {TOKEN, twin}


def enrol(client, token, *claimed):
    """The answer to a registration with the account header once per ``claimed``. The address and
    the body name somebody else each time: neither may decide whose phone it is."""
    headers = [(b"x-signed-in-account", c.encode()) for c in claimed]
    return client.put(
        f"/api/v1/devices/{token}",
        json={"environment": "production", "account": "body"},
        headers=[*headers, (b"x-signed-in-email", b"email@example.com")],
    ).status_code


def owners(db):
    """Each phone's account, by the first character of its token."""
    push.phones(db)  # makes the table a refused registration does not
    return {r["token"][0]: r["account"] for r in db.all("SELECT token, account FROM fk_devices")}


@pytest.mark.parametrize("flag", [None, "false"])
def test_accounts_are_ignored_unless_required(tmp_path, monkeypatch, flag):
    if flag:
        monkeypatch.setenv("APNS_REQUIRE_ACCOUNT", flag)
    _, db, client = build(tmp_path, monkeypatch)
    assert enrol(client, "a" * 64) == enrol(client, "b" * 64, "kim") == 204
    assert enrol(client, "c" * 64, "kim", "sam") == 204
    assert owners(db) == {"a": None, "b": None, "c": None}
    push.register(db, "a" * 64, "production", account="original")
    assert enrol(client, "a" * 64, "other") == 204
    assert owners(db)["a"] == "original"


@pytest.mark.parametrize(
    "claimed",
    [(), ("",), (" ",), ("kim sam",), ("kim\t",), ("kim,sam",), ("kim", "sam"), ("kim", "kim")]
    + [("kím",), ("kim\x7f",), ("k" * 256,)],
)
def test_a_required_account_must_be_one_exact_value(tmp_path, monkeypatch, claimed):
    monkeypatch.setenv("APNS_REQUIRE_ACCOUNT", "true")
    _, db, client = build(tmp_path, monkeypatch)
    assert enrol(client, TOKEN, *claimed) == 403
    assert owners(db) == {}


def test_push_forget_account_removes_only_that_accounts_phones(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("APNS_REQUIRE_ACCOUNT", "true")
    _, db, client = build(tmp_path, monkeypatch)
    push.register(db, "a" * 64, "production")  # from before accounts were required
    for token, account in (("b", "Kim"), ("c", "Kim"), ("d", "kim"), ("b", "-kim")):
        assert enrol(client, token * 64, account) == 204
    assert owners(db) == {"a": None, "b": "-kim", "c": "Kim", "d": "kim"}

    def forget(account):
        assert cli.main(["push-forget-account", "--", account]) == 0
        return capsys.readouterr().out.strip()

    assert forget("Kim") == "removed 1"
    assert forget("Kim") == "removed 0"
    assert owners(db) == {"a": None, "b": "-kim", "d": "kim"}
    assert forget("-kim") == "removed 1"
    assert enrol(client, "a" * 64, "kim") == 204  # opened again, so it has an account now
    assert forget("kim") == "removed 2"
    subject = "id|" + "x" * 252
    assert enrol(client, TOKEN, subject) == 204
    assert enrol(client, TOKEN, "wrong", "other") == 403
    assert forget(subject) == "removed 1"
    assert owners(db) == {}


@pytest.mark.parametrize(
    "given",
    [[], ["--"], ["--", ""], ["--", " "], ["--", "kim,sam"], ["--", "kim sam"]]
    + [["--", "kim", "sam"], ["-kim"], ["-hkim"], ["--kim=sam"], ["kim", "--sam"]],
)
def test_push_forget_account_never_repeats_what_it_refused(tmp_path, monkeypatch, capsys, given):
    _, db, _ = build(tmp_path, monkeypatch)
    push.register(db, TOKEN, "production", account="kim")
    assert cli.main(["push-forget-account", *given]) == 1
    said = capsys.readouterr()
    assert said.out.startswith("failed:") and "kim" not in said.out + said.err
    assert owners(db) == {"a": "kim"}


# 5. The payload the phone team builds against, made by the code above so it cannot drift.


def test_the_deal_alert_fixture_is_what_a_deal_alert_sends(tmp_path, monkeypatch):
    s, db, client = build(tmp_path, monkeypatch)
    pushover(monkeypatch)
    apple = apple_answers(monkeypatch)
    client.put(f"/api/v1/devices/{TOKEN}", json={"environment": "production"})
    sweeps(s, db, client)
    deal = next(r for r in apple.requests if b'"open":"deals/' in r.content)
    assert json.loads(deal.content) == json.loads(FIXTURE.read_text())
