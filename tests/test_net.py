#!/usr/bin/env python3
"""antigua_core/net.py: untrusted URLs only reach the public internet.

DNS and HTTP are faked, so nothing here touches the network.

    python3 tests/test_net.py      # also works under pytest
"""

import importlib
import socket
import sys
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))
importlib.import_module("_isolated")  # temp data dir; must precede antigua_core
net = importlib.import_module("antigua_core.net")

HOSTS = {
    "public.test": ["93.184.216.34"],
    "public6.test": ["2606:4700::1111"],
    "lan.test": ["192.168.1.10"],
    "mixed.test": ["93.184.216.34", "10.0.0.5"],
    "mapped.test": ["::ffff:192.168.1.1"],
    "cgnat.test": ["100.64.0.1"],
    "localhost": ["127.0.0.1"],
}


def fake_getaddrinfo(host, port, *_args, **_kwargs):
    if host in HOSTS:
        addresses = HOSTS[host]
    else:
        try:
            addresses = [str(net.ipaddress.ip_address(host))]
        except ValueError as exc:
            raise socket.gaierror(host) from exc
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port)) for a in addresses]


socket.getaddrinfo = fake_getaddrinfo


class FakeResponse:
    def __init__(self, status, location=None):
        self.status_code = status
        self.headers = {"Location": location} if location else {}
        self.is_redirect = location is not None and status in {301, 302, 303, 307, 308}
        self.closed = False

    def close(self):
        self.closed = True


class FakeSession:
    def __init__(self, routes):
        self.routes = routes
        self.fetched = []

    def get(self, url, **kwargs):
        assert kwargs["allow_redirects"] is False
        self.fetched.append(url)
        return self.routes[url]


def test_public_and_private_hosts():
    assert net.is_public_url("https://public.test/recipe")
    assert net.is_public_url("http://public6.test/")
    for url in (
        "http://lan.test/",
        "http://mixed.test/",
        "http://mapped.test/",
        "http://cgnat.test/",
        "http://localhost:9393/health",
        "http://127.0.0.1/",
        "http://[::1]/",
        "http://192.168.1.1/admin",
        "ftp://public.test/file",
        "file:///etc/passwd",
        "http://no-such-host.test/",
        "not a url",
    ):
        assert not net.is_public_url(url), url


def test_redirects_are_checked_at_every_hop():
    session = FakeSession(
        {
            "https://public.test/a": FakeResponse(302, "/b"),
            "https://public.test/b": FakeResponse(200),
        }
    )
    response = net.get_untrusted("https://public.test/a", timeout=1, session=session)
    assert response.status_code == 200
    assert session.fetched == ["https://public.test/a", "https://public.test/b"]

    session = FakeSession({"https://public.test/a": FakeResponse(301, "http://lan.test/x")})
    with pytest.raises(net.UnsafeUrlError):
        net.get_untrusted("https://public.test/a", timeout=1, session=session)
    assert session.fetched == ["https://public.test/a"]


def test_refused_before_any_request():
    session = FakeSession({})
    with pytest.raises(net.UnsafeUrlError):
        net.get_untrusted("http://10.20.30.40:8123/api/states", timeout=1, session=session)
    assert session.fetched == []
    assert issubclass(net.UnsafeUrlError, requests.RequestException)  # callers' handlers catch it


def test_redirect_loop_stops():
    session = FakeSession({"https://public.test/a": FakeResponse(302, "https://public.test/a")})
    with pytest.raises(net.UnsafeUrlError):
        net.get_untrusted("https://public.test/a", timeout=1, session=session)
    assert len(session.fetched) == net.MAX_REDIRECTS + 1


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
