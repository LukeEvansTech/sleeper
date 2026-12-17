"""No test reaches the network: a fetch of official art fails as if offline, unless a test fakes it.
Nor does one use the channels, keys or settings of the shell it was started in: a faked failure
sends an alert, and unless the test replaces the sender a real channel would get it."""

import os
import socket

import pytest
from sleeper import photos, pictures

OURS = ("SLEEPER_", "EBAY_", "APPRISE_", "APNS_", "APP_VERSION")


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch):
    for name in [n for n in os.environ if n.startswith(OURS)]:
        monkeypatch.delenv(name)


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    def refuse(url):
        raise OSError(f"tests are offline: {url}")

    resolve, connect = socket.getaddrinfo, socket.socket.connect

    def local(host):
        if host not in (None, "localhost", "127.0.0.1", "::1"):
            pytest.fail(f"Unexpected network call to {host!r}. Fake the transport in this test.")

    def resolve_local(host, *args, **kwargs):
        local(host)
        return resolve(host, *args, **kwargs)

    def connect_local(sock, address):
        if isinstance(address, tuple):
            local(address[0])
        return connect(sock, address)

    monkeypatch.setattr(socket, "getaddrinfo", resolve_local)
    monkeypatch.setattr(socket.socket, "connect", connect_local)
    monkeypatch.setattr(photos, "_get", refuse)
    monkeypatch.setattr(photos, "download", lambda _src, dest: dest if dest.is_file() else None)
    # nor a listing photo: none is kept unless a test fakes the download
    monkeypatch.setattr(pictures.images, "download", lambda *_a, **_k: "")
