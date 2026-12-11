"""Fetching URLs that came from outside: search results, web pages, a model.

A recipe or how-to page is picked from web search results, so its address is
chosen by whoever wrote the result. Fetched naively, ``http://192.168.1.1/...``
or a public page that redirects there would make this server send a request
into the house network on someone else's behalf (server-side request forgery).

:func:`get_untrusted` only fetches ``http``/``https`` URLs whose host resolves
to public addresses, follows redirects itself and checks every hop the same
way. Known gap: the name is resolved once for the check and again by the
HTTP client, so a DNS server that answers differently the second time could
still slip through; the guard stops ordinary links and redirects.
"""

from __future__ import annotations

import ipaddress
import socket
from typing import TYPE_CHECKING
from urllib.parse import urljoin, urlparse

import requests

if TYPE_CHECKING:
    from collections.abc import Mapping

MAX_REDIRECTS = 5


class UnsafeUrlError(requests.RequestException):
    """The URL is not http(s), or its host is not a public address."""


def is_public_url(url: str) -> bool:
    """Tell whether a URL is http(s) and every address its host has is public.

    Args:
        url: The URL to check.

    Returns:
        True only when the scheme is http or https and the host resolves, and
        every address is globally routable (no loopback, private, link-local,
        carrier-grade NAT, multicast or reserved range).
    """
    parts = urlparse(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return False
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port or 0, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        return False
    addresses = {str(info[4][0]) for info in infos}
    return bool(addresses) and all(_is_global(a) for a in addresses)


def _is_global(address: str) -> bool:
    """Tell whether one address is globally routable.

    An IPv4 address written as IPv6 (``::ffff:192.168.1.1``) is judged as the
    IPv4 address it carries.

    Args:
        address: An IPv4 or IPv6 address, without a zone index.

    Returns:
        True when the address is public.
    """
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global


def get_untrusted(
    url: str,
    *,
    timeout: float,
    headers: Mapping[str, str] | None = None,
    session: requests.Session | None = None,
) -> requests.Response:
    """GET a URL that came from outside, refusing anything not on the public internet.

    Args:
        url: The address to fetch.
        timeout: Seconds for each request (connect and read).
        headers: Extra request headers.
        session: The session to use; a plain request when None.

    Returns:
        The final response after at most :data:`MAX_REDIRECTS` redirects.

    Raises:
        UnsafeUrlError: If the URL or any redirect target is not public, or
            there are too many redirects.
        requests.RequestException: If the request itself fails.
    """
    if session is None:
        with requests.Session() as own:
            return get_untrusted(url, timeout=timeout, headers=headers, session=own)
    for _ in range(MAX_REDIRECTS + 1):
        if not is_public_url(url):
            msg = f"refusing a non-public address: {urlparse(url).hostname or url!r}"
            raise UnsafeUrlError(msg)
        response = session.get(
            url, headers=dict(headers or {}), timeout=timeout, allow_redirects=False
        )
        location = response.headers.get("Location")
        if not (response.is_redirect and location):
            return response
        response.close()
        url = urljoin(url, location)
    msg = f"more than {MAX_REDIRECTS} redirects"
    raise UnsafeUrlError(msg)
