"""Pinned-egress HTTP client for provider calls (SSRF hardening, CWE-918).

`validate_base_url`/`assert_public_egress` vet a host, but the SDK then resolves DNS again
when it connects — a rebind in that gap wins. This module resolves once, verifies every
resolved address is public, and pins the connection to that exact IP (TCP → IP, TLS SNI +
cert verification → original hostname). Redirects are disabled so a 3xx cannot bounce the
client to an internal address.

The client is built with ``httpx2`` — the HTTP library the OpenAI and Anthropic SDKs use
internally and require for a custom ``http_client`` (the Anthropic SDK rejects a plain
``httpx.AsyncClient``). ``httpx2`` ships as a dependency of those SDKs, so it is always
present wherever an adapter runs.

Only engaged when private URLs are disallowed (production). In development it returns None
and the SDK's default client is used.
"""

import ipaddress
import socket
from urllib.parse import urlparse

import httpx2

from llm_playground.helpers.security import SecurityError, _check_ip_public


def _resolve_pinned_ip(hostname: str) -> str:
    """Return one public IP for hostname, raising SecurityError if any resolved IP is private."""
    try:
        literal = ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        _check_ip_public(literal, hostname)
        return hostname

    try:
        infos = socket.getaddrinfo(hostname, None)
    except socket.gaierror as exc:
        raise SecurityError(f"Could not resolve host '{hostname}'.") from exc
    if not infos:
        raise SecurityError(f"Host '{hostname}' did not resolve.")

    first_public: str | None = None
    for info in infos:
        addr = info[4][0]
        _check_ip_public(ipaddress.ip_address(addr), hostname)  # raises if any address is private
        if first_public is None:
            first_public = addr
    assert first_public is not None
    return first_public


def _pin_request(request: "httpx2.Request", ip: str) -> None:
    """Rewrite a request to connect to `ip` while keeping the original host for TLS and Host."""
    original_host = request.url.host
    request.extensions = {**request.extensions, "sni_hostname": original_host}
    request.headers["Host"] = (
        original_host if request.url.port is None else f"{original_host}:{request.url.port}"
    )
    request.url = request.url.copy_with(host=ip)


class _PinnedTransport(httpx2.AsyncHTTPTransport):
    """Transport that connects to a pre-vetted IP instead of re-resolving the hostname."""

    def __init__(self, ip: str) -> None:
        super().__init__()
        self._ip = ip

    async def handle_async_request(self, request: "httpx2.Request") -> "httpx2.Response":
        _pin_request(request, self._ip)
        return await super().handle_async_request(request)


def build_pinned_http_client(
    base_url: str | None, *, timeout: float, allow_private: bool
) -> "httpx2.AsyncClient | None":
    """Return an IP-pinned, redirect-disabled client, or None to use the SDK default.

    Raises SecurityError (via `_resolve_pinned_ip`) if the host resolves to a private IP.
    """
    if allow_private or not base_url:
        return None
    hostname = urlparse(base_url).hostname
    if not hostname:
        return None
    ip = _resolve_pinned_ip(hostname)
    return httpx2.AsyncClient(
        transport=_PinnedTransport(ip),
        timeout=timeout,
        follow_redirects=False,
    )
