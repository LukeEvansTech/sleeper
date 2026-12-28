"""A Gixen observation is independent of approval, reservations and delivery receipts."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
import test_snipes
from fieldkit import delivery, notify, push
from sleeper import ebay_api, gixen, snipes, sweep, watchlist
from sleeper.db import DB
from test_web import FakeBrowser

ITEM = test_snipes.ITEM
URL = test_snipes.URL
env = test_snipes.env
SEND, CHANNEL = notify.send, notify.channel_result  # the real ones: env replaces them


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


@pytest.fixture
def out(poll, monkeypatch):  # pylint: disable=unused-argument
    """What each destination answers next, below the choice between send and deliver."""
    out = SimpleNamespace(channel=["sent"], phone=[200], channels=[], phones=[])

    def answer(answers):
        return answers.pop(0) if len(answers) > 1 else answers[0]

    def channel(*args):
        out.channels.append(args[1])
        return answer(out.channel)

    def phone(*args, **kwargs):
        out.phones.append((args[2], kwargs["open"]))
        return [push.Result("example", answer(out.phone), "")]

    monkeypatch.setattr(notify, "send", SEND)
    monkeypatch.setattr(notify, "channel_result", CHANNEL)
    monkeypatch.setattr(notify, "_apprise", channel)
    monkeypatch.setattr(push, "send", phone)
    return out


def test_snipe_status_retries_only_the_channel_that_refused(env, out):
    out.channel = [notify.REFUSED, "sent"]
    approved = snipes.decide(env.db, env.s, ITEM, env.q()["ticket"], "approve")
    snipes.submit(env.db, env.s, approved)
    title = "PSA 10 · Scheduled on Gixen"
    assert env.q()["state"] == "scheduled" and not env.q()["notified"]
    assert out.phones == [(title, f"deals/{ITEM}/psa")] and out.channels == [title]
    assert snipes.tell(env.db, env.s) == ["sent"]
    assert len(out.phones) == 1 and out.channels == [title] * 2
    assert env.q()["notified"] and not env.q()["notifying_until"]
    assert not snipes.tell(env.db, env.s) and env.calls == [(ITEM, 3398)]
    history, _ = notify.history(env.db, 10)
    assert [h["title"] for h in history].count(title) == 2  # one an attempt, as for results
    env.db.run("UPDATE snipes SET state='uncertain',notified=0")
    assert snipes.tell(env.db, env.s) == ["sent"]
    assert len(out.phones) == 2 and out.phones[1][0] == out.channels[2]
    assert "Check My Snipes" in out.phones[1][0]


def test_a_refused_proposal_keeps_its_receipts_until_the_bid_changes(env, out):
    def sweep_now():
        sweep.run(env.db, env.s, browser=lambda: FakeBrowser([ebay_api.row(env.item)]))
        return env.q()

    env.db.run("UPDATE snipes SET notified=0")
    out.channel = [notify.REFUSED]
    first = sweep_now()
    assert len(out.phones) == len(out.channels) == 1 and not first["notified"]
    alerts = env.db.one("SELECT alerts FROM runs ORDER BY id DESC LIMIT 1")["alerts"]
    assert alerts.startswith("failed: ")  # the sweep is no success (health.DELIVERED)
    # Another ticket for the same bid: the phone has this proposal already.
    env.db.run("UPDATE snipes SET revision='older'")
    second = sweep_now()
    assert second["ticket"] != first["ticket"] and not second["notified"]
    assert len(out.phones) == 1 and len(out.channels) == 2
    # Another bid is another proposal, and going back to the first is one more.
    for n, cap in enumerate([30, 60], 2):
        env.db.save_want(env.w | {"max": {"any": cap}}, 1)
        assert sweep_now()["bid"] == {30: 2427, 60: 3398}[cap]
        assert len(out.phones) == n and len(out.channels) == n + 1
    out.channel = ["sent"]
    assert sweep_now()["notified"] and len(out.phones) == 3
    sweep_now()
    assert len(out.phones) == 3 and len(out.channels) == 5


def test_a_second_stop_of_the_same_auction_is_told_again(env, out):
    env.item["currentBidPrice"]["value"] = "40.00"
    for n in (1, 2):
        env.db.run("UPDATE snipes SET state='stopped',notified=0")
        assert snipes.tell(env.db, env.s) == ["sent"] and len(out.phones) == n
        sweep.run(env.db, env.s, browser=lambda: FakeBrowser([ebay_api.row(env.item)]))
        assert env.q()["state"] == "review" and len(out.phones) == n


def test_a_manual_bid_after_a_stop_nobody_was_told_of_is_a_new_alert(env, out, monkeypatch):
    monkeypatch.setattr(snipes, "live", lambda *_: False)
    env.db.run("UPDATE snipes SET state='skipped'")
    out.channel = [notify.REFUSED]
    for n in (1, 2):
        terms = env.client.get(f"/api/v1/snipes/{ITEM}?manual=psa").json()
        approved = snipes.decide(env.db, env.s, ITEM, terms["ticket"], "approve", "35")
        snipes.submit(env.db, env.s, approved)
        assert env.q()["state"] == "stopped" and not env.q()["notified"]
        assert len(out.phones) == len(out.channels) == n
    assert not env.calls


def test_an_unconfirmed_snipe_alert_is_sent_again(env, out):
    """A repeated alert is a nuisance. A missing one can cost a second bid."""
    settings = replace(env.s, common=replace(env.s.common, apprise_urls=""))
    push.register(env.db, "a" * 64, "sandbox")
    env.db.run("UPDATE snipes SET state='uncertain',notified=0")
    out.phone = [0, 200]
    assert snipes.tell(env.db, settings)[0].startswith("failed: ")
    assert not env.q()["notified"]
    assert snipes.tell(env.db, settings) == ["sent"]
    assert env.q()["notified"] and len(out.phones) == 2


def test_an_outage_of_both_destinations_retries_both(env, out):
    """Only the channel can say it refused. A phone that timed out must not count as told."""
    env.db.run("UPDATE snipes SET state='uncertain',notified=0")
    out.channel, out.phone = [notify.REFUSED, "sent"], [0, 200]
    assert snipes.tell(env.db, env.s)[0].startswith("failed: ")
    assert snipes.tell(env.db, env.s) == ["sent"]
    assert env.q()["notified"] and len(out.phones) == len(out.channels) == 2


def test_an_unsent_alert_survives_the_upgrade(env, out):
    env.db.run("UPDATE snipes SET state='scheduled',notified=0")
    env.db.run("ALTER TABLE snipes DROP COLUMN notice")
    db = DB(env.s.common.db_path)
    out.channel = [notify.REFUSED, "sent"]
    assert snipes.tell(db, env.s)[0].startswith("failed: ")
    assert snipes.tell(db, env.s) == ["sent"] and not snipes.tell(db, env.s)
    assert len(out.phones) == 1 and len(out.channels) == 2
    assert db.one("SELECT notified FROM snipes")["notified"]


def test_a_send_cut_off_by_a_crash_is_repeated_at_once(env, out, monkeypatch):
    env.db.run("UPDATE snipes SET state='uncertain',notified=0")
    with monkeypatch.context() as patch:
        # The process dies in the send: the claim and an open receipt are all that is left.
        run = env.db.run
        patch.setattr(env.db, "run", lambda sql, *a: "UPDATE snipes" in sql or run(sql, *a))
        patch.setattr(notify, "_apprise", lambda *_a: (_ for _ in ()).throw(SystemExit))
        with pytest.raises(SystemExit):
            snipes.tell(env.db, env.s)
    assert env.q()["notifying_until"] and not snipes.tell(env.db, env.s)
    env.db.run("UPDATE snipes SET notifying_until=1")
    assert snipes.tell(env.db, env.s) == ["sent"]
    assert env.q()["notified"] and len(out.channels) == 1
