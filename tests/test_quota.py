"""eBay's calls left today: read from eBay, shown on /metrics, and a full Run now refused when
too few are left. Every card name here is made up."""

import datetime as dt
import json
from dataclasses import replace

from sleeper import config, quota
from sleeper.ebay_api import BrowseAPI
from test_phone_want import GOOD, env  # noqa: F401  pylint: disable=unused-import

RATES = {
    "rateLimits": [
        {
            "resources": [
                {
                    "name": "buy.browse",
                    "rates": [{"remaining": 7, "reset": "2026-12-14T08:00:00.000Z"}],
                },
                {"name": "buy.browse.item.bulk", "rates": [{"remaining": 5000, "reset": "x"}]},
            ]
        }
    ]
}


def test_the_client_reads_the_calls_left_and_none_when_ebay_will_not_say():
    def http(req):
        if "oauth2/token" in req.full_url:
            return 200, json.dumps({"access_token": "tok", "expires_in": 7200}).encode()
        return 200, json.dumps(RATES).encode()

    assert BrowseAPI("id", "secret", fetch=http).left() == (7, "2026-12-14T08:00:00.000Z")
    assert BrowseAPI("id", "secret", fetch=lambda req: (500, b"")).left() is None


def test_run_now_is_refused_when_too_few_calls_are_left(env, monkeypatch):  # noqa: F811
    _db, client = env
    assert client.post("/api/v1/wants", json={**GOOD, "enabled": "on"}).status_code == 201
    monkeypatch.setattr(quota, "left", lambda s: (0, "2026-12-14T08:00:00.000Z"))
    monkeypatch.setattr(quota, "last", lambda: 0)
    assert "sleeper_ebay_calls_left 0" in client.get("/metrics").text
    went = client.post(
        "/runs/now", headers={"Origin": "https://sleeper.example"}, follow_redirects=False
    )
    assert went.headers["location"] == "/runs?run=ebay-limit"
    page = client.get("/runs?run=ebay-limit").text
    assert "eBay allows 0 more calls today" in page and "starts again at 08:00 UTC" in page

    monkeypatch.setattr(quota, "last", lambda: -1)
    monkeypatch.setattr(quota, "left", lambda s: (-1, ""))  # eBay would not say: nothing is refused
    assert quota.short(_db, None) == "" and "ebay_calls_left" not in client.get("/metrics").text


def test_a_fresh_read_passes_the_ten_minute_memory(monkeypatch):
    class Keys:  # pylint: disable=too-few-public-methods
        ebay_api, ebay_client_id, ebay_client_secret = True, "id", "secret"

    answers = [(900, "a"), (3, "b")]
    monkeypatch.setattr(quota.BrowseAPI, "left", lambda self: answers.pop(0))
    monkeypatch.setattr(quota._Seen, "at", 0.0)  # pylint: disable=protected-access
    assert quota.left(Keys)[0] == 900 and quota.left(Keys)[0] == 900  # remembered
    assert quota.left(Keys, fresh=True)[0] == 3 and quota.last() == 3  # after a sweep


def test_reserve_until_ebays_reset_in_the_sweep_timezone(env):  # noqa: F811
    db, _ = env
    s = config.Settings(schedule="0 2,9,14,20 * * *")
    s = replace(s, common=replace(s.common, timezone="Europe/London"))
    now = dt.datetime.fromisoformat("2026-12-18T18:05:00Z")
    end = "2026-12-19T08:00:00.000Z"
    cost, count, hours = quota.forecast(db, s, now, end)
    assert cost >= 225 and (count, hours) == (2, 14)
    assert quota.forecast(db, s, now, "")[1:] == (4, 24)
    assert quota.forecast(db, s, now, "2026-12-18T08:00:00Z")[1:] == (4, 24)
    # The 9am London sweep is exactly at 08:00 UTC in summer and uses the next day's allowance.
    july = now.replace(month=7, hour=6)
    assert quota.forecast(db, s, july, "2026-07-18T08:00:00Z")[1:] == (0, 2)
    assert quota.forecast(db, s, july, "2026-07-18T08:00:01Z")[1:] == (1, 2)


def test_spend_on_regions_last_and_reduce_newest_checks_first(env, monkeypatch):  # noqa: F811
    db, _ = env
    s = config.Settings(ebay_client_id="example", ebay_client_secret="example")
    now = dt.datetime.fromisoformat("2026-12-18T18:05:00Z")
    end = "2026-12-19T08:00:00.000Z"
    monkeypatch.setattr(quota, "forecast", lambda *_: (900, 2, 14))

    def allowed(calls):
        monkeypatch.setattr(quota, "left", lambda _: (calls, end))
        return [m for m in (5, 15, 25, 35, 45) if quota.optional(db, s, now=now.replace(minute=m))]

    assert allowed(3030) == [5, 15, 25, 35, 45]
    assert quota.optional(db, s, regional=True, now=now)
    assert allowed(2230) == [5, 15, 25, 35, 45]
    assert not quota.optional(db, s, regional=True, now=now)
    assert allowed(2100) == [5, 35]
    assert allowed(2000) == [5]
    assert allowed(1953) == []
    assert allowed(-1) == []
    assert not quota.optional(db, s, regional=True, now=now)
    allowed(2849)
    assert quota.short(db, s)
    allowed(2850)
    assert not quota.short(db, s)
    monkeypatch.setattr(quota.runs, "busy", lambda _: True)
    assert not allowed(5000)
    assert not quota.optional(db, s, regional=True, now=now)
