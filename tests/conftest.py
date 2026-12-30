"""No test reaches the network: a fetch of official art fails as if offline, unless a test fakes it.
Nor does one use the channels, keys or settings of the shell it was started in: a faked failure
sends an alert, and unless the test replaces the sender a real channel would get it."""

import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from fieldkit import testing
from playwright.sync_api import sync_playwright
from sleeper import photos, pictures

OURS = ("SLEEPER_", "EBAY_", "APPRISE_", "APNS_", "APP_VERSION")


offline = pytest.fixture(autouse=True)(testing.offline)


@pytest.fixture(autouse=True)
def _named_scroll_regions(monkeypatch):
    """Every page any test reads: a wide table's wrapper takes the keyboard and has its own name."""
    send = TestClient.request

    def request(*args, **kwargs):
        got = send(*args, **kwargs)
        if "text/html" in got.headers.get("content-type", ""):
            names = []
            for tag in re.findall(
                r'<\w+ [^>]*class="(?:[^"]* )?scroll(?: [^"]*)?"[^>]*>', got.text
            ):
                name = re.search(r' aria-label="([^"]*\S[^"]*)"', tag)
                assert name and ' tabindex="0"' in tag and ' role="region"' in tag, tag
                names.append(name[1])
            assert len(names) == len(set(names)), names
        return got

    monkeypatch.setattr(TestClient, "request", request)


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch):
    for name in [n for n in os.environ if n.startswith(OURS)]:
        monkeypatch.delenv(name)


@pytest.fixture(autouse=True)
def _fake_photos(monkeypatch):
    def refuse(url):
        raise OSError(f"tests are offline: {url}")

    monkeypatch.setattr(photos, "_get", refuse)
    monkeypatch.setattr(photos, "download", lambda _src, dest: dest if dest.is_file() else None)
    # nor a listing photo: none is kept unless a test fakes the download
    monkeypatch.setattr(pictures.images, "download", lambda *_a, **_k: "")


@pytest.fixture
def require_chromium():
    with sync_playwright() as pw:
        binary = Path(pw.chromium.executable_path)
        folder = next((p for p in binary.parents if p.name.startswith("chromium-")), binary)
        shell = folder.with_name(folder.name.replace("chromium-", "chromium_headless_shell-"))
        if not binary.exists() and not shell.exists():
            pytest.skip("Playwright Chromium is not installed")
