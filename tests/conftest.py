"""No test reaches the network: a fetch of official art fails as if offline, unless a test fakes it."""

import pytest
from sleeper import photos, pictures


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    def refuse(url):
        raise OSError(f"tests are offline: {url}")

    monkeypatch.setattr(photos, "_get", refuse)
    # nor a listing photo: none is kept unless a test fakes the download
    monkeypatch.setattr(pictures.images, "download", lambda *_a, **_k: "")
