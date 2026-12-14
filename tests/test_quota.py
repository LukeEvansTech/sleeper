"""eBay's calls left today: read from eBay, shown on /metrics, and a full Run now refused when
too few are left. Every card name here is made up."""

import json

from sleeper import quota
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
