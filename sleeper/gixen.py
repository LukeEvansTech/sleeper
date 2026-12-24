"""One isolated Playwright CLI session per approved auction. Never replay Add."""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import urllib.parse
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, NamedTuple

from .config import Snipes

log = logging.getLogger(__name__)

# A poll cannot sign in between checking an auction and verifying its submission.
_ACCOUNT = threading.Lock()
SCRIPT = Path(__file__).with_name("gixen.js")


def snipe_bid(r: dict) -> float | None:
    """The bid a Gixen snipe defaults to: the verdict's max bid (value.snipe_bid). None when there is
    no bid that keeps it a deal, or it is below the next minimum bid."""
    best = r["v"].snipe
    return float(best) if best and best > 0 else None


def gixen_link(item_id: str, bid: float | None) -> str:
    """Gixen's add-snipe form with the item (and bid) filled in; Luke signs in and presses Add."""
    q = {"itemid": item_id} | ({"maxbid": f"{bid:.2f}"} if bid else {})
    return "https://www.gixen.com/autosnipe.php?" + urllib.parse.urlencode(q)


def _cli(root: Path, session: str, *args: str) -> str:
    # The CLI launches a daemon. Give it neither the app's secrets nor a shared profile.
    env = {k: os.environ[k] for k in ("PATH", "PLAYWRIGHT_BROWSERS_PATH") if k in os.environ}
    if "PLAYWRIGHT_BROWSERS_PATH" not in env:
        cache = "Library/Caches" if sys.platform == "darwin" else ".cache"
        env["PLAYWRIGHT_BROWSERS_PATH"] = str(Path.home() / cache / "ms-playwright")
    env.update(HOME=str(root), XDG_CACHE_HOME=str(root), TMPDIR=str(root))
    result = subprocess.run(
        [sys.executable, "-m", "playwright", "cli", f"-s={session}", "--raw", *args],
        cwd=root,
        env=env,
        timeout=40,
        capture_output=True,
        check=True,
        text=True,
    )
    return result.stdout.strip()


@contextmanager
def _session(opts: Snipes, item: str = "", bid: int = 0) -> Iterator[Callable[[str], object]]:
    """Keep the credentials, profile and browser output inside one temporary directory."""
    session = secrets.token_hex(6)
    # The credential file is removed explicitly before the daemon closes.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        root = Path(folder)
        config = {
            "browser": {
                # An empty channel makes the CLI treat bundled Chromium as a system browser on Linux.
                "browserName": "chromium",
                "contextOptions": {"javaScriptEnabled": False, "serviceWorkers": "block"},
            }
        }
        (root / "config.json").write_text(json.dumps(config), encoding="utf-8")
        script = SCRIPT.read_text(encoding="utf-8").strip().removesuffix(";")

        def action(step: str) -> object:
            # --filename keeps secrets out of argv. All CLI output and artifacts are private
            # to the temporary directory. Only exact result codes ever leave this function.
            data = {
                "step": step,
                "item": item,
                "bid": f"{bid/100:.2f}",
                "username": opts.username,
                "password": opts.password,
            }
            path = root / "action.js"
            path.write_text(
                script.replace("/* input */ null", json.dumps(data), 1), encoding="utf-8"
            )
            try:
                return json.loads(_cli(root, session, "run-code", "--filename=action.js"))
            finally:
                path.unlink(missing_ok=True)

        try:
            _cli(root, session, "open", "--config=config.json", "--idle-timeout=60000")
            yield action
        finally:
            try:
                _cli(root, session, "close")
            except (OSError, subprocess.SubprocessError, ValueError):
                pass  # The isolated session also has an idle timeout.


class Snapshot(NamedTuple):
    items: dict[str, str]
    mirror: bool


def poll(opts: Snipes) -> Snapshot | None:
    """Read only item numbers, known statuses and whether a mirror was advertised."""
    try:
        with _ACCOUNT, _session(opts) as action:
            result = action("poll")
            if not isinstance(result, dict) or not isinstance(result.get("mirror"), bool):
                return None
            rows = result.get("items")
            if isinstance(rows, dict) and all(
                re.fullmatch(r"[0-9]{9,15}", item)
                and status in ("scheduled", "won", "lost", "outbid", "check")
                for item, status in rows.items()
            ):
                return Snapshot(rows, result["mirror"])
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return None


def schedule(opts: Snipes, item: str, bid: int, ready: Callable[[], bool]) -> str:
    """Check My Snipes first, then make at most one submission and read it back."""
    result = "stopped"
    stage = "account check"
    try:
        with _ACCOUNT, _session(opts, item, bid) as action:
            before = action("inspect")
            if before in ("exists", "scheduled"):
                result = "uncertain"  # never edit or take credit for a manual bid
                return result
            if before != "clear":
                log.warning("Snipe stopped: could not check My Snipes")
                return "stopped"
            if not ready():
                log.warning("Snipe stopped: final auction or reservation check failed")
                return "stopped"
            stage = "Add form"
            result = "uncertain"
            added = action("add")
            if added == "unsent":
                log.warning("Snipe stopped: Gixen Add form failed before submission")
                return "stopped"
            if added == "submitted":
                stage = "confirmation"
                if action("verify") == "scheduled":
                    result = "scheduled"
            if result == "uncertain":
                log.warning("Snipe unconfirmed during Gixen %s", stage)
    except (OSError, subprocess.SubprocessError, ValueError):
        # Browser errors can contain credentials. Log only the stage, never the exception.
        log.warning("Gixen %s failed, snipe %s", stage, result)
    return result
