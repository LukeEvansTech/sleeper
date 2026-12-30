"""Exercise whole billing periods and concurrent requests without contacting a provider."""

import json
from concurrent.futures import ThreadPoolExecutor
from email.utils import formatdate

import pytest
from fieldkit import net
from sleeper import catalogue
from sleeper import catalogue_quota as quota
from sleeper.db import DB


@pytest.fixture(name="clock")
def fixture_clock(monkeypatch):
    now = [20000 * quota.DAY + 100]
    monkeypatch.setattr(quota, "time", lambda: now[0])
    return now


def reply(status=200, headers=None, **metadata):
    body = json.dumps({"_metadata": metadata, "data": []}).encode()
    return net.Response(status, headers or {}, body, len(body), 1, 0)


@pytest.mark.parametrize("service,burst,delay", [("justtcg", 8, 2700), ("pokewallet", 16, 88)])
def test_pacing_persists_through_restart_without_midnight_burst(
    tmp_path, clock, service, burst, delay
):
    clock[0] -= 101
    db = DB(tmp_path / "cards.db")
    for _ in range(burst):
        quota.reserve(db, service)
    db = DB(db.path)
    with pytest.raises(quota.Limited) as exc:
        quota.reserve(db, service)
    assert exc.value.headers["Retry-After"] == str(delay)
    clock[0] += delay - 0.25
    assert quota.status(db, service).ready == 0
    clock[0] += 0.25
    assert quota.status(db, service).ready == 1
    quota.reserve(db, service)
    assert quota.status(db, service).ready == 0
    clock[0] += delay * 200
    assert quota.status(db, service).ready == burst


@pytest.mark.parametrize(
    "service,bounds",
    [
        ("justtcg", [(60, 10), (quota.DAY, 100), (31 * quota.DAY, 1000)]),
        ("pokewallet", [(quota.HOUR, 100), (quota.DAY, 1000)]),
    ],
)
def test_sustained_demand_stays_within_every_window(tmp_path, clock, service, bounds):
    db = DB(tmp_path / "cards.db")
    start = clock[0]
    requests = []
    while clock[0] <= start + bounds[-1][0]:
        try:
            quota.reserve(db, service)
            requests.append(clock[0] - start)
        except quota.Limited as exc:
            wait = int(exc.headers["Retry-After"])
            assert wait > 0
            clock[0] += wait
    for seconds, maximum in bounds:
        assert sum(t <= seconds for t in requests) <= maximum
    assert len(requests) > 950


@pytest.mark.usefixtures("clock")
def test_concurrent_reservations_never_overspend(tmp_path):
    db = DB(tmp_path / "cards.db")

    def attempt(_):
        try:
            quota.reserve(db, "justtcg")
            return True
        except quota.Limited:
            return False

    with ThreadPoolExecutor(max_workers=10) as pool:
        assert sum(pool.map(attempt, range(30))) == 8
    assert quota.status(db, "justtcg").ready == 0 and quota.status(db, "pokewallet").ready == 16


@pytest.mark.usefixtures("clock")
def test_concurrent_misses_and_empty_cache_hits_spend_one_request(tmp_path, monkeypatch):
    db = DB(tmp_path / "cards.db")
    calls = []

    def request(*_, **_kwargs):
        calls.append(1)
        return reply(apiDailyRequestsRemaining=2, apiRequestsRemaining=1)

    monkeypatch.setattr(net, "request", request)
    with ThreadPoolExecutor(max_workers=6) as pool:
        assert list(pool.map(lambda _: catalogue.just_quotes(db, "test", 42), range(6))) == [[]] * 6
    assert quota.status(db, "justtcg").ready == 1
    quota.reserve(db, "justtcg")
    assert catalogue.just_quotes(db, "test", 42) == []
    with pytest.raises(quota.Limited):
        catalogue.just_quotes(db, "test", 43)
    assert len(calls) == 1


def test_wallet_counts_all_paths_and_respects_account_limits(tmp_path, clock, monkeypatch):
    db = DB(tmp_path / "cards.db")
    calls = []

    def request(_, url, **_kwargs):
        calls.append(url)
        return reply(headers={"x-ratelimit-remaining-hour": "2", "x-ratelimit-remaining-day": "4"})

    monkeypatch.setattr(net, "request", request)
    for path in ("/sets", "/search"):
        catalogue.keyed(db, "pokewallet", "test", path)
    with pytest.raises(quota.Limited):
        catalogue.keyed(db, "pokewallet", "test", "/images/example")
    assert len(calls) == 2
    clock[0] += quota.HOUR
    assert quota.status(db, "pokewallet").ready == 2
    quota.reserve(db, "pokewallet")
    quota.reserve(db, "pokewallet")
    clock[0] += quota.HOUR
    assert quota.status(db, "pokewallet").ready == 0
    clock[0] += quota.DAY
    assert quota.status(db, "pokewallet").ready == 16


@pytest.mark.usefixtures("clock")
def test_delayed_reply_cannot_restore_spent_credits(tmp_path):
    db = DB(tmp_path / "cards.db")
    first = quota.reserve(db, "justtcg")
    second = quota.reserve(db, "justtcg")
    quota.record(db, "justtcg", second, reply(apiDailyRequestsRemaining=1))
    quota.record(db, "justtcg", first, reply(apiDailyRequestsRemaining=8))
    assert quota.status(db, "justtcg").ready == 1
    quota.reserve(db, "justtcg")
    assert quota.status(db, "justtcg").ready == 0


@pytest.mark.parametrize("header", ["7200", "date", "broken"])
def test_provider_retry_after_and_cooldown(tmp_path, clock, header):
    db = DB(tmp_path / "cards.db")
    delay = 3600 if header == "broken" else 7200
    if header == "date":
        header = formatdate(clock[0] + 7200, usegmt=True)
    call = quota.reserve(db, "justtcg")
    quota.record(db, "justtcg", call, reply(429, {"retry-after": header}))
    with pytest.raises(quota.Limited) as exc:
        quota.reserve(DB(db.path), "justtcg")
    assert int(exc.value.headers["Retry-After"]) == delay
    clock[0] += delay
    assert quota.status(db, "justtcg").ready > 0


def test_failed_call_is_charged_and_legacy_pause_is_honoured(tmp_path, clock, monkeypatch):
    db = DB(tmp_path / "cards.db")
    db.put("pokewallet.pause", clock[0] + 300)
    with pytest.raises(quota.Limited):
        quota.reserve(db, "pokewallet")
    clock[0] += 300

    def offline(*args, **_kwargs):
        raise OSError("timeout")

    monkeypatch.setattr(net, "request", offline)
    with pytest.raises(OSError):
        catalogue.keyed(db, "pokewallet", "test", "/sets")
    assert quota.status(db, "pokewallet").ready == 15


def test_provider_exhaustion_cannot_trigger_extra_call_before_midnight(
    tmp_path, clock, monkeypatch
):
    db = DB(tmp_path / "cards.db")
    calls = []

    def request(*_args, **_kwargs):
        calls.append(1)
        return reply(apiDailyRequestsRemaining=0, apiRequestsRemaining=200)

    monkeypatch.setattr(net, "request", request)
    assert catalogue.just_quotes(db, "test", 42) == []
    clock[0] += quota.HOUR
    with pytest.raises(quota.Limited) as exc:
        catalogue.just_quotes(db, "test", 43)
    assert len(calls) == 1 and "00:00:00 UTC" in str(exc.value)
    clock[0] = (clock[0] // quota.DAY + 1) * quota.DAY
    assert len(calls) == 1
    assert catalogue.just_quotes(db, "test", 43) == [] and len(calls) == 2


def test_missing_provider_counts_keep_local_budget(tmp_path, clock):
    db = DB(tmp_path / "cards.db")
    for _ in range(8):
        call = quota.reserve(db, "justtcg")
        quota.record(
            db, "justtcg", call, reply(apiDailyRequestsRemaining=None, apiRequestsRemaining=False)
        )
    assert quota.status(db, "justtcg").ready == 0
    clock[0] += 2700
    assert quota.status(db, "justtcg").ready == 1


@pytest.mark.parametrize("header", ["45", "date"])
def test_outage_pauses_provider_until_retry_after(tmp_path, clock, monkeypatch, header):
    db = DB(tmp_path / "cards.db")
    if header == "date":
        header = formatdate(clock[0] + 45, usegmt=True)
    responses = iter([reply(), reply(503, {"retry-after": header}), reply()])
    monkeypatch.setattr(net, "request", lambda *args, **kwargs: next(responses))
    assert catalogue.just_quotes(db, "test", 42) == []
    with pytest.raises(quota.Limited) as exc:
        catalogue.just_quotes(db, "test", 43)
    assert exc.value.headers["Retry-After"] == "45"
    db = DB(db.path)
    clock[0] += 44
    assert catalogue.just_quotes(db, "test", 42) == []
    with pytest.raises(quota.Limited):
        catalogue.just_quotes(db, "test", 44)
    assert quota.status(db, "pokewallet").ready == 16
    clock[0] += 1
    assert catalogue.just_quotes(db, "test", 43) == []
    assert quota.status(db, "justtcg").ready == 5


@pytest.mark.parametrize("header", ["", "broken", "0", "Wed, 21 Oct 2015 07:28:00 GMT"])
def test_outage_without_future_retry_still_fails(tmp_path, monkeypatch, header):
    db = DB(tmp_path / "cards.db")
    response = reply(503, {"retry-after": header} if header else {})
    monkeypatch.setattr(net, "request", lambda *args, **kwargs: response)
    with pytest.raises(ValueError, match="Card service unavailable"):
        catalogue.keyed(db, "pokewallet", "test", "/sets")
    assert quota.status(db, "pokewallet").ready == 15
