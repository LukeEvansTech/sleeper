"""One sent alert is written whole or not at all: its deals, the sweep's page and the first-run mark."""

# pylint: disable=redefined-outer-name  # pytest fixtures are injected by name
from dataclasses import replace

import pytest
from sleeper import sweep
from test_web import BIN, FakeBrowser, env  # noqa: F401  pylint: disable=unused-import


def _full_disk_after(db, n):
    """The write of the run's history fails once it holds ``n`` rows."""
    db.run(f"""CREATE TRIGGER full_disk BEFORE INSERT ON run_alerts
               WHEN (SELECT count(*) FROM run_alerts WHERE run_id = NEW.run_id) >= {n}
               BEGIN SELECT RAISE(ABORT, 'disk full'); END""")


def _told(db, run_id):
    """The items each ledger holds for the run: (alerts, run_alerts)."""
    return tuple(
        {r["item_id"] for r in db.all(f"SELECT item_id FROM {table} WHERE run_id = ?", run_id)}
        for table in ("alerts", "run_alerts")
    )


@pytest.mark.parametrize("first", [False, True])
def test_a_failed_write_keeps_no_part_of_a_grouped_alert(env, monkeypatch, first):  # noqa: F811
    s, db, client = env
    s = replace(s, alert_individual=1)
    client.post(
        "/api/import",
        json={"wants": [{"set": "DBS", "who": "Vegito", "q": "v", "max": {"any": 900}}]},
    )
    db.put("baseline_done", not first)
    monkeypatch.setattr(sweep.notify, "send", lambda *a, **k: "sent")
    rows = [{**BIN, "id": str(n), "price": f"${n}.00"} for n in (601, 602, 603, 604)]
    ids = {r["id"] for r in rows}

    # the second row of the group: the first run's summary covers all, a later run's first deal is alone
    alone = set() if first else {"601"}
    _full_disk_after(db, len(alone) + 1)
    run1 = sweep.run(db, s, browser=lambda: FakeBrowser(rows))
    assert db.one("SELECT status FROM runs WHERE id = ?", run1)["status"] == "failed"
    assert _told(db, run1) == (alone, alone)
    assert db.get("baseline_done", False) is not first

    db.run("DROP TRIGGER full_disk")
    run2 = sweep.run(db, s, browser=lambda: FakeBrowser(rows))
    assert _told(db, run2) == (ids - alone, ids - alone)
    assert db.get("baseline_done", False) is True

    cheaper = [{**r, "price": "$400.00"} for r in rows]
    sweep.run(db, s, browser=lambda: FakeBrowser(cheaper))
    page = client.get(f"/run/{run2}").text
    assert {i for i in ids if f"/deal/{i}/psa" in page} == ids - alone
