"""sleeper command line.

python -m sleeper serve                 # web UI on 127.0.0.1:8080 plus the scheduled sweeps
python -m sleeper sweep [--only Vegito] [--no-notify]
python -m sleeper push-test             # one test alert to every registered phone
python -m sleeper push-forget DEVICE    # remove one phone, by the characters push-test shows
python -m sleeper push-forget-account -- ACCOUNT   # remove every phone of one account
python -m sleeper import export.json    # load wants, ceilings and pop from a JSON export
python -m sleeper grading import cards.txt [--owner NAME] [--submission REF] [--dry-run]
python -m sleeper grading pictures [--dry-run]   # fetch each stored card's own picture
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys

from fieldkit import guard, logs, push

from . import accounts, config, grading, sweep
from .db import DB

log = logging.getLogger(__name__)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="sleeper")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve")
    sub.add_parser("push-test")
    sub.add_parser("push-forget").add_argument("device")
    # no -h and any number of values: argparse would repeat an account it refused
    sub.add_parser("push-forget-account", add_help=False).add_argument("account", nargs="*")
    sw = sub.add_parser("sweep")
    sw.add_argument("--only", default="", help="comma-separated substrings of want names")
    sw.add_argument("--no-notify", action="store_true")
    im = sub.add_parser("import")
    im.add_argument("path")
    gr = sub.add_parser("grading").add_subparsers(dest="grading_cmd", required=True)
    gi = gr.add_parser(
        "import",
        help="add one card per line of PSA's descriptions; every run adds its lines again",
    )
    gi.add_argument("path")
    gi.add_argument("--owner", default=grading.ME, help="whose cards: me (yours) or a name")
    gi.add_argument("--submission", default="", help="submission number; made when not known")
    gi.add_argument("--dry-run", action="store_true", help="count the lines, store nothing")
    gp = gr.add_parser("pictures", help="fetch the picture of each card that has none yet")
    gp.add_argument("--dry-run", action="store_true", help="list what would be looked up")
    a, unknown = ap.parse_known_args(argv)
    if a.cmd == "push-forget-account" and (unknown or not one_account(a.account)):
        print("failed: expected one exact account after --")
        return 1
    if unknown:
        ap.error(f"unrecognized arguments: {' '.join(unknown)}")
    logs.setup()
    s = config.load()
    db = DB(s.common.db_path)

    if a.cmd == "serve":
        import uvicorn

        from .web import create_app

        app = create_app(s, db, start_scheduler=True)
        port = int(os.environ.get("PORT", "8080"))
        if s.host not in guard.LOCAL and not s.common.public_url:
            log.warning(
                "Listening on %s with no SLEEPER_PUBLIC_URL set: sign-in is the gateway's job",
                s.host,
            )
        uvicorn.run(app, host=s.host, port=port, log_config=None)
        return 0
    if a.cmd == "sweep":
        run_id = sweep.run(
            db, s, trigger="some cards" if a.only else "cli", only=a.only, notify_on=not a.no_notify
        )
        row = db.one("SELECT status FROM runs WHERE id = ?", run_id)
        return 0 if row and row["status"] == "success" else 1
    if a.cmd == "push-test":
        return push_test(db, s)
    if a.cmd == "push-forget":
        said = push.forget_device(db, a.device)
        print(said)
        return 0 if said == "removed" else 1
    if a.cmd == "push-forget-account":
        print(f"removed {push.forget_account(db, a.account[0])}")
        return 0
    if a.cmd == "import":
        with open(a.path, encoding="utf-8") as f:
            print(sweep.load_export(db, json.load(f)))
        return 0
    if a.cmd == "grading" and a.grading_cmd == "pictures":
        return grading_pictures(db, s, a.dry_run)
    if a.cmd == "grading":
        return grading_import(db, a, s)
    return 2


def one_account(given: list[str]) -> bool:
    return len(given) == 1 and accounts.exact(given[0])


def push_test(db: DB, s: config.Settings) -> int:
    """0 when every phone took the alert, or none is registered."""
    with db.tx() as c:
        c.executescript(push.SCHEMA)  # the table the phone's first registration would make
    results = push.test(db, s.common)
    if not results and not db.all("SELECT 1 FROM fk_devices LIMIT 1"):
        print("No devices registered.")
        return 0
    print(push.report(results))
    return 0 if results and all(r.status == 200 for r in results) else 1


def grading_pictures(db: DB, s: config.Settings, dry_run: bool) -> int:
    """Fetch the cards' own pictures; names each card left without one. 1 when any is left."""
    if dry_run:
        rows = [dict(r) for r in db.all("SELECT * FROM grading_cards ORDER BY id")]
        todo = [c for c in rows if not grading.picture(c, s.refs_dir)]
        for c in todo:
            found = grading.printing(c)
            look = f"look up {found[0]} {found[1]}" if found else "no printing to look up"
            print(f"card {c['id']} {c['name'] or 'not read'}: {look}")
        print(f"would look up {sum(1 for c in todo if grading.printing(c))} of {len(todo)}")
        return 0
    done = grading.fetch_pictures(db, s.refs_dir)
    for c, got in done:
        if not got:
            print(f"card {c['id']} {c['name'] or 'not read'}: no picture found")
    print(f"fetched {sum(1 for _, got in done if got)} of {len(done)}")
    return 1 if any(not got for _, got in done) else 0


def grading_import(db: DB, a: argparse.Namespace, s: config.Settings) -> int:
    """Counts only: the lines say what Luke sent, which stays out of logs."""
    with open(a.path, encoding="utf-8") as f:
        text = f.read()
    lines = [x for x in text.splitlines() if x.strip()]
    unread = sum(not grading.parse_line(x)["name"] for x in lines)
    if a.dry_run:
        print(f"would add {len(lines)}, unparsed {unread}")
        return 0
    sub_id = None
    if a.submission:
        row = db.one("SELECT id FROM submissions WHERE ref = ?", a.submission)
        sub_id = (
            row["id"] if row else db.run("INSERT INTO submissions (ref) VALUES (?)", a.submission)
        )
    added, unread = grading.add_cards(db, text, grading.owner_of(a.owner), sub_id)
    got = sum(1 for _, name in grading.fetch_pictures(db, s.refs_dir) if name)
    print(f"added {len(added)}, unparsed {unread}, pictures fetched {got}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
