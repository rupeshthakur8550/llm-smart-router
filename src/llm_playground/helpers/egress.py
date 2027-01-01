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

from llm_playground.api.base import MAX_SSE_EVENT_BYTES, MAX_UPSTREAM_RESPONSE_BYTES
from llm_playground.helpers.security import SecurityError, _check_ip_public


class UpstreamResponseLimitError(httpx2.TransportError):
    """A provider response violated a pre-parser size or encoding limit."""


def is_response_limit_error(exc: BaseException) -> bool:
    """Find a transport rejection through an SDK's connection-error wrapper."""
    current: BaseException | None = exc
    for _ in range(6):
        if current is None:
            return False
        if isinstance(current, UpstreamResponseLimitError):
            return True
        current = current.__cause__ or current.__context__
    return False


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
    if first_public is None:
        raise SecurityError(f"Host '{hostname}' did not resolve to a public IP.")
    return first_public


def _pin_request(request: "httpx2.Request", ip: str) -> None:
    """Rewrite a request to connect to `ip` while keeping the original host for TLS and Host."""
    original_host = request.url.host
    request.extensions = {**request.extensions, "sni_hostname": original_host}
    request.headers["Host"] = (
        original_host if request.url.port is None else f"{original_host}:{request.url.port}"
    )
    request.url = request.url.copy_with(host=ip)


class _LimitedResponseStream(httpx2.AsyncByteStream):
    """Bound upstream body bytes before an SDK parser can accumulate the response."""

    def __init__(self, stream: httpx2.AsyncByteStream, *, max_bytes: int, is_sse: bool) -> None:
        self._stream = stream
        self._max_bytes = max_bytes
        self._is_sse = is_sse
        self._body_bytes = 0
        self._event_bytes = 0
        self._partial_line = bytearray()

    def _check_sse_events(self, chunk: bytes) -> None:
        pending = self._partial_line
        pending.extend(chunk)
        while (newline := pending.find(b"\n")) >= 0:
            line_size = newline + 1
            line = bytes(pending[:line_size])
            del pending[:line_size]
            self._event_bytes += line_size
            if self._event_bytes > MAX_SSE_EVENT_BYTES:
                raise UpstreamResponseLimitError("Upstream SSE event exceeds size limit")
            if line.rstrip(b"\r\n") == b"":
                self._event_bytes = 0
        if self._event_bytes + len(pending) > MAX_SSE_EVENT_BYTES:
            raise UpstreamResponseLimitError("Upstream SSE event exceeds size limit")

    async def __aiter__(self):  # type: ignore[no-untyped-def]
        try:
            async for chunk in self._stream:
                self._body_bytes += len(chunk)
                if self._body_bytes > self._max_bytes:
                    raise UpstreamResponseLimitError("Upstream response body exceeds size limit")
                if self._is_sse:
                    self._check_sse_events(chunk)
                yield chunk
        finally:
            await self._stream.aclose()

    async def aclose(self) -> None:
        await self._stream.aclose()


class _PinnedTransport(httpx2.AsyncHTTPTransport):
    """Transport that connects to a pre-vetted IP instead of re-resolving the hostname."""

    def __init__(self, ip: str, *, max_response_bytes: int = MAX_UPSTREAM_RESPONSE_BYTES) -> None:
        super().__init__(
            limits=httpx2.Limits(
                max_connections=100,
                max_keepalive_connections=20,
                keepalive_expiry=30.0,
            )
        )
        self._ip = ip
        self._max_response_bytes = max_response_bytes

    async def handle_async_request(self, request: "httpx2.Request") -> "httpx2.Response":
        _pin_request(request, self._ip)
        request.headers["Accept-Encoding"] = "identity"
        response = await super().handle_async_request(request)
        encoding = response.headers.get("content-encoding", "identity").strip().lower()
        if encoding != "identity":
            await response.aclose()
            raise UpstreamResponseLimitError("Compressed upstream responses are not supported")
        content_length = response.headers.get("content-length")
        if content_length is not None:
            try:
                if int(content_length) > self._max_response_bytes:
                    await response.aclose()
                    raise UpstreamResponseLimitError(
                        f"Upstream Content-Length {content_length} exceeds limit "
                        f"{self._max_response_bytes}"
                    )
            except ValueError:
                pass
        response.stream = _LimitedResponseStream(
            response.stream,
            max_bytes=self._max_response_bytes,
            is_sse="text/event-stream" in response.headers.get("content-type", "").lower(),
        )
        return response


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
        timeout=httpx2.Timeout(timeout, connect=min(5.0, timeout)),
        follow_redirects=False,
    )
