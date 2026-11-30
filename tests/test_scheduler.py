"""The sweep schedule across a clock change: the next sweep is the real distance away."""

import datetime as dt

from fieldkit import scheduler

LONDON = "Europe/London"


def seconds_to_next(now_utc: dt.datetime) -> float:
    return (
        scheduler.next_time("0 2,8,14,20 * * *", LONDON, now_utc).timestamp() - now_utc.timestamp()
    )


def test_next_sweep_after_the_clocks_go_back():
    # 01:30 BST on 2026-10-25, the first of two 01:xx hours; 02:00 GMT is 90 minutes away, not 30.
    assert seconds_to_next(dt.datetime(2026, 10, 25, 0, 30, tzinfo=dt.UTC)) == 5400


def test_next_sweep_after_the_clocks_go_forward():
    # 00:30 GMT on 2027-03-28; 02:00 does not exist, so the sweep is never behind now.
    assert 0 < seconds_to_next(dt.datetime(2027, 3, 28, 0, 30, tzinfo=dt.UTC)) <= 3600 * 2
