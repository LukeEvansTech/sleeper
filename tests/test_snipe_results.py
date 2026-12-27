"""A Gixen observation is independent of approval, reservations and delivery receipts."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
import test_snipes
from fieldkit import delivery, notify, push
from sleeper import gixen, watchlist

ITEM = test_snipes.ITEM
URL = test_snipes.URL
env = test_snipes.env


@pytest.fixture
def poll(env, monkeypatch):
    now = env.q()["updated"] + 10
    monkeypatch.setattr(watchlist, "time", SimpleNamespace(time=lambda: now))
    env.notices.clear()
    env.s = replace(
        env.s,
        common=replace(
            env.s.common,
            apns_topic="example",
            apns_key_id="id",
            apns_team_id="team",
            apns_key="fixture",
        ),
    )
    env.channels = []

    def channel(*args):
        env.channels.append(args)
        return "sent"

    def phone(*args, **kwargs):
        env.notices.append((args, kwargs))
        return [push.Result("example", 200, "")]

    monkeypatch.setattr(notify, "channel_result", channel)
    monkeypatch.setattr(push, "send", phone)

    def read(rows, settings=None, seconds=watchlist.POLL_INTERVAL, mirror=False):
        nonlocal now
        now += seconds
        current = None if rows is None else gixen.Snapshot(rows, mirror)
        monkeypatch.setattr(gixen, "poll", lambda _: current)
        watchlist.poll(env.db, settings or env.s)
        return env.client.get("/api/v1/watchlist").json()

    return read


def test_hourly_poll_ignores_old_ten_minute_deadline(env, poll):
    page = poll({ITEM: "scheduled"})
    last = watchlist.snapshot(env.db, env.s)
    assert last["retry"] == last["checked"] + 3600
    env.db.put("my_snipes", last | {"retry": last["checked"] + 600})
    assert poll({ITEM: "lost"}, seconds=3599) == page
    assert not env.notices
    assert poll({ITEM: "lost"}, seconds=1)["snipes"][0]["status"]["label"] == "Lost"
    assert len(env.notices) == 1


def test_missed_hourly_checks_mark_scheduled_bids_stale(env, poll, monkeypatch):
    poll({ITEM: "scheduled"})
    checked = watchlist.snapshot(env.db, env.s)["checked"]
    monkeypatch.setattr(watchlist.time, "time", lambda: checked + 7200)
    assert not env.client.get("/api/v1/watchlist").json()["stale"]
    monkeypatch.setattr(watchlist.time, "time", lambda: checked + 7201)
    page = env.client.get("/api/v1/watchlist").json()
    assert page["stale"] and page["snipes"][0]["status"]["state"] == "check"


def test_repeated_failures_still_back_off_beyond_an_hour(env, poll):
    poll({ITEM: "scheduled"})
    assert poll(None)["stale"]
    assert poll(None)["stale"]
    assert poll({ITEM: "won"})["stale"]
    assert not env.notices
    assert not poll({ITEM: "won"})["stale"]
    assert len(env.notices) == 1


@pytest.mark.parametrize("result", ["won", "lost"])
def test_manual_snipe_result_opens_ended_listing_once(env, poll, result):
    before = env.q()
    settings = replace(env.s, snipes=replace(env.s.snipes, enabled=False))
    poll({ITEM: "scheduled"}, settings)
    env.db.run("UPDATE listings SET active=0")
    poll({ITEM: "outbid"}, settings)
    poll({ITEM: "check"}, settings)
    assert not env.notices
    page = poll({ITEM: result}, settings)
    (bid,) = page["snipes"]
    assert bid["status"] == {"state": result, "label": result.title(), "url": watchlist.MY_SNIPES}
    assert page["reserved"] == 0
    detail = env.client.get(f"/api/v1/deals/{ITEM}/psa").json()
    assert detail["snipe"] == bid["status"]
    (notice,) = env.notices
    args, info = notice
    assert args == (env.db, settings.common, f"You {result} the auction", env.item["title"])
    assert env.channels[0][3] == URL + f"/deal/{ITEM}/psa"
    assert info["open"] == f"deals/{ITEM}/psa" and info["collapse"] == f"snipe/{ITEM}"
    assert poll({ITEM: result}, settings)["snipes"] == [bid]
    assert poll(None, settings)["snipes"] == [bid]
    assert poll({}, settings, seconds=3601)["snipes"] == [bid]
    assert not poll({}, settings, seconds=8 * 86400)["snipes"]
    poll({ITEM: result}, settings)
    assert env.notices == [notice] and env.q() == before and not env.calls


@pytest.mark.parametrize("state", ["scheduled", "uncertain"])
def test_confirmed_result_never_frees_a_reservation(env, poll, state):
    env.db.run("UPDATE snipes SET state=?", state)
    before = env.q()
    poll({ITEM: "scheduled"})
    poll({})
    assert not env.notices
    page = poll({ITEM: "lost"})
    assert page["snipes"][0]["status"]["label"] == "Lost"
    assert page["reserved"] == 38.98 and env.q() == before
    assert len(env.notices) == 1 and not env.calls


def test_first_sync_and_account_switch_never_announce_old_results(env, poll):
    other = replace(env.s, snipes=replace(env.s.snipes, username="another"))
    assert poll({ITEM: "won"})["snipes"][0]["status"]["label"] == "Won"
    poll({ITEM: "won"})
    poll({ITEM: "lost"}, other)
    assert watchlist.Index(env.db, other).bids[ITEM]["status"]["label"] == "Lost"
    assert watchlist.Index(env.db, env.s).bids[ITEM]["status"]["state"] == "review"
    assert poll({ITEM: "lost"})["snipes"][0]["status"]["label"] == "Lost"
    assert not env.notices


def test_upgrade_keeps_old_results_quiet_but_reports_a_scheduled_bid(env, poll):
    live = "123456789013"
    poll({ITEM: "check", live: "scheduled"})
    old = watchlist.snapshot(env.db, env.s)
    del old["results"]
    env.db.put("my_snipes", old)
    page = poll({ITEM: "lost", live: "won"})
    assert {r["status"]["label"] for r in page["snipes"]} == {"Won", "Lost"}
    assert [args[3] for args, _ in env.notices] == [f"eBay item {live}"]


def test_corrected_result_is_labelled_and_keeps_first_confirmation_time(env, poll):
    poll({ITEM: "scheduled"})
    poll({ITEM: "lost"})
    first = env.db.one("SELECT observed FROM snipe_results")["observed"]
    poll({ITEM: "won"})
    poll({ITEM: "won"})
    poll({ITEM: "lost"}, seconds=watchlist.WEEK + 1)
    poll({ITEM: "lost"})
    assert [args[2] for args, _ in env.notices] == [
        "You lost the auction",
        "Updated result · You won the auction",
        "Updated result · You lost the auction",
    ]
    assert env.db.one("SELECT observed FROM snipe_results")["observed"] == first


def test_old_pending_results_expire_even_if_the_snipe_returns(env, poll):
    muted = replace(env.s, common=replace(env.s.common, apprise_urls="", apns_key=""))
    poll({ITEM: "scheduled"}, muted)
    poll({ITEM: "won"}, muted)
    assert env.db.one("SELECT alert FROM snipe_results")["alert"] == "pending"
    poll({}, seconds=watchlist.WEEK + 1)
    poll({ITEM: "won"})
    assert env.db.one("SELECT alert FROM snipe_results")["alert"] == "expired"
    assert not env.notices and not env.channels


@pytest.mark.parametrize("refresh", [False, True])
def test_a_phone_only_result_waits_for_delivery(env, poll, monkeypatch, refresh):
    settings = replace(env.s, common=replace(env.s.common, apprise_urls=""))
    push.register(env.db, "a" * 64, "sandbox")
    poll({ITEM: "scheduled"}, settings)

    def expire(*_args, **_kwargs):
        push.forget(env.db, "a" * 64)
        return []

    deliver = delivery.deliver

    def finish(*args, **kwargs):
        receipt = deliver(*args, **kwargs)
        if refresh:
            push.register(env.db, "a" * 64, "sandbox")
        return receipt

    with monkeypatch.context() as m:
        m.setattr(push, "send", expire)
        m.setattr(delivery, "deliver", finish)
        poll({ITEM: "won"}, settings)
    assert env.db.one("SELECT alert FROM snipe_results")["alert"] == "pending"
    push.register(env.db, "a" * 64, "sandbox")
    poll({}, settings)
    assert env.db.one("SELECT alert FROM snipe_results")["alert"] == "sent"
    assert len(env.notices) == 1


def test_push_only_result_waits_for_a_current_phone(env, poll, monkeypatch):
    settings = replace(env.s, common=replace(env.s.common, apprise_urls="", apns_keep_days=1))
    push.register(env.db, "a" * 64, "sandbox")
    poll({ITEM: "scheduled"}, settings)
    push.register(env.db, "a" * 64, "sandbox", now=0)
    poll({ITEM: "lost"}, settings)
    assert not env.notices
    assert env.db.one("SELECT alert FROM snipe_results")["alert"] == "pending"

    # The phone can also drop out during delivery, after the initial check.
    push.register(env.db, "a" * 64, "sandbox")
    with monkeypatch.context() as patch:
        patch.setattr(delivery, "deliver", lambda *_a, **_k: delivery.Result((), "off"))
        poll({}, settings)
    assert env.db.one("SELECT alert FROM snipe_results")["alert"] == "pending"
    poll({}, settings)
    poll({}, settings)
    assert len(env.notices) == 1
    assert env.db.one("SELECT alert FROM snipe_results")["alert"] == "sent"


def test_retry_only_the_rejected_channel_after_a_successful_push(env, poll, monkeypatch):
    attempts = iter(["failed", "sent"])

    def channel(*args):
        env.channels.append(args)
        return next(attempts)

    monkeypatch.setattr(notify, "channel_result", channel)
    poll({ITEM: "scheduled"})
    poll({ITEM: "won"})
    poll({ITEM: "won"})
    poll({})
    assert len(env.notices) == 1 and len(env.channels) == 2
    assert env.db.one("SELECT alert FROM snipe_results")["alert"] == "sent"


@pytest.mark.parametrize("state", ["unknown", "off"])
def test_ambiguous_or_disabled_delivery_is_not_replayed(env, poll, monkeypatch, state):
    def phone(*args, **kwargs):
        env.notices.append((args, kwargs))
        return [push.Result("example", 0, "Timeout")] if state == "unknown" else []

    monkeypatch.setattr(push, "send", phone)
    monkeypatch.setattr(notify, "channel_result", lambda *_: "off")
    push.phones(env.db)
    poll({ITEM: "scheduled"})
    poll({ITEM: "lost"})
    poll({})
    assert len(env.notices) == 1
    expected = "pending" if state == "unknown" else "off"
    assert env.db.one("SELECT alert FROM snipe_results")["alert"] == expected


def test_failed_result_alert_retries_without_listing_or_another_bid(env, poll, monkeypatch):
    item = "123456789013"
    poll({item: "scheduled"})
    attempts = iter([503, 200])

    def send(*args, **kwargs):
        env.notices.append((args, kwargs))
        return [push.Result("example", next(attempts), "")]

    monkeypatch.setattr(push, "send", send)
    poll({item: "won"})
    assert env.db.one("SELECT alert FROM snipe_results")["alert"] == "pending"
    poll({})
    assert env.db.one("SELECT alert FROM snipe_results")["alert"] == "sent"
    poll({})
    assert len(env.notices) == 2 and not env.calls
    args, info = env.notices[1]
    assert len(env.channels) == 1
    assert args[3] == f"eBay item {item}" and info["open"] is None


def test_mirror_outage_never_reverses_a_win_or_settles_another_bid(env, poll):
    live = "123456789013"
    poll({ITEM: "scheduled", live: "scheduled"}, mirror=True)
    poll({ITEM: "won", live: "scheduled"}, mirror=True)
    for rows in ({ITEM: "lost", live: "lost"}, {ITEM: "check", live: "check"}):
        page = poll(rows)
        assert {bid["status"]["state"] for bid in page["snipes"]} == {"won", "check"}
    assert len(env.notices) == 1
    page = poll({ITEM: "won", live: "lost"}, mirror=True)
    assert {bid["status"]["state"] for bid in page["snipes"]} == {"won", "lost"}
    assert len(env.notices) == 2


def test_delivery_unavailable_before_any_attempt_retries(env, poll, monkeypatch):
    poll({ITEM: "scheduled"})
    with monkeypatch.context() as patch:
        patch.setattr(delivery, "deliver", lambda *_a, **_k: delivery.Result((), "unknown"))
        poll({ITEM: "lost"})
    assert not env.notices
    poll({ITEM: "lost"})
    poll({ITEM: "lost"})
    assert len(env.notices) == 1 and len(env.channels) == 1


def test_single_server_bids_after_mirror_subscription_ends(env, poll):
    later = "123456789013"
    poll({ITEM: "scheduled"}, mirror=True)
    poll({})
    page = poll({ITEM: "lost", later: "lost"})
    assert {bid["item_id"]: bid["status"]["state"] for bid in page["snipes"]} == {
        ITEM: "check",
        later: "lost",
    }
    assert [args[3] for args, _ in env.notices] == [f"eBay item {later}"]


def test_correction_refers_to_the_result_already_visible_in_watchlist(env, poll):
    assert poll({ITEM: "lost"})["snipes"][0]["status"]["label"] == "Lost"
    assert not env.notices
    poll({ITEM: "won"})
    assert [args[2] for args, _ in env.notices] == ["Updated result · You won the auction"]


def test_pending_alert_survives_an_account_switch_without_crossing_accounts(env, poll):
    muted = replace(env.s, common=replace(env.s.common, apprise_urls="", apns_key=""))
    poll({ITEM: "scheduled"}, muted)
    poll({ITEM: "won"}, muted)
    poll({ITEM: "lost"}, replace(env.s, snipes=replace(env.s.snipes, username="another")))
    assert not env.notices
    poll({ITEM: "won"})
    assert [args[2] for args, _ in env.notices] == ["You won the auction"]
