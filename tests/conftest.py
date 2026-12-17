"""No test reaches the network: a fetch of official art fails as if offline, unless a test fakes it.
Nor does one use the channels, keys or settings of the shell it was started in: a faked failure
sends an alert, and unless the test replaces the sender a real channel would get it."""

import os

import pytest
from fieldkit import testing
from sleeper import photos, pictures

OURS = ("SLEEPER_", "EBAY_", "APPRISE_", "APNS_", "APP_VERSION")


offline = pytest.fixture(autouse=True)(testing.offline)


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
