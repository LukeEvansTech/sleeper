"""One isolated Playwright CLI session per approved auction. Never replay Add."""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import tempfile
import urllib.parse
from pathlib import Path
from typing import Callable

from .config import Snipes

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


def schedule(opts: Snipes, item: str, bid: int, ready: Callable[[], bool]) -> str:
    """Check My Snipes first, then make at most one submission and read it back."""
    result = "stopped"
    try:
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

            def action(step: str) -> str:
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
                before = action("inspect")
                if before in ("exists", "scheduled"):
                    result = "uncertain"  # never edit or take credit for a manual bid
                    return result
                if before != "clear" or not ready():
                    return "stopped"
                result = "uncertain"
                added = action("add")
                if added == "unsent":
                    return "stopped"
                if added == "submitted" and action("verify") == "scheduled":
                    result = "scheduled"
            finally:
                try:
                    _cli(root, session, "close")
                except (OSError, subprocess.SubprocessError, ValueError):
                    pass  # The isolated session also has an idle timeout.
    except (OSError, subprocess.SubprocessError, ValueError):
        # Setup failures are safe stops. Once Add may have run, keep the reservation.
        pass
    return result
