"""Bounded process-local provider SDK client reuse with in-flight ownership."""

import asyncio
import hashlib
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable, Hashable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import anyio

from llm_playground.api.base import ProviderError

_log = logging.getLogger(__name__)


@dataclass(slots=True)
class _ClientEntry:
    client: Any
    active: int
    last_used: float
    retired: bool = False


class ProviderClientRegistry:
    """Reuse SDK clients while keeping construction, eviction, and shutdown bounded."""

    def __init__(self, *, capacity: int = 64, idle_seconds: float = 300.0) -> None:
        self._capacity = capacity
        self._idle_seconds = idle_seconds
        self._lock = threading.RLock()
        self._entries: dict[Hashable, _ClientEntry] = {}
        self._minimum_versions: OrderedDict[str, int] = OrderedDict()

    def _acquire(self, key: Hashable, factory: Callable[[], Any]) -> tuple[_ClientEntry, list[Any]]:
        retired: list[Any] = []
        now = time.monotonic()
        with self._lock:
            if isinstance(key, tuple) and isinstance(key[0], str):
                minimum = self._minimum_versions.get(key[0], 0)
                if isinstance(key[1], int) and key[1] < minimum:
                    raise ProviderError(
                        "Provider connection version is obsolete.",
                        status_code=503,
                        code="UPSTREAM_UNAVAILABLE",
                    )
            for old_key, entry in list(self._entries.items()):
                if entry.active == 0 and (
                    entry.retired or now - entry.last_used >= self._idle_seconds
                ):
                    retired.append(entry.client)
                    del self._entries[old_key]
            entry = self._entries.get(key)
            if entry is None or entry.retired:
                if len(self._entries) >= self._capacity:
                    idle = [(k, e) for k, e in self._entries.items() if e.active == 0]
                    if not idle:
                        raise ProviderError(
                            "Provider client registry is at capacity.",
                            status_code=503,
                            code="UPSTREAM_UNAVAILABLE",
                        )
                    oldest_key, oldest = min(idle, key=lambda item: item[1].last_used)
                    retired.append(oldest.client)
                    del self._entries[oldest_key]
                entry = _ClientEntry(client=factory(), active=0, last_used=now)
                self._entries[key] = entry
            entry.active += 1
            entry.last_used = now
            return entry, retired

    def _release(self, key: Hashable, entry: _ClientEntry) -> Any | None:
        with self._lock:
            entry.active -= 1
            entry.last_used = time.monotonic()
            if entry.active == 0 and entry.retired:
                if self._entries.get(key) is entry:
                    del self._entries[key]
                return entry.client
        return None

    @asynccontextmanager
    async def lease(self, key: Hashable, factory: Callable[[], Any]) -> AsyncIterator[Any]:
        """Keep a client alive until all concurrent users have finished."""
        entry, retired = await asyncio.to_thread(self._acquire, key, factory)
        try:
            for client in retired:
                await self._close_client(client)
            yield entry.client
        finally:
            to_close = self._release(key, entry)
            if to_close is not None:
                await self._close_client(to_close)

    @staticmethod
    async def _close_client(client: Any) -> None:
        with anyio.CancelScope(shield=True):
            try:
                await client.close()
            except Exception:
                _log.exception("Provider client close failed")

    def retire_scope(self, scope: str, *, minimum_version: int) -> None:
        """Stop reusing all clients for a changed connection scope."""
        with self._lock:
            self._minimum_versions[scope] = max(
                minimum_version, self._minimum_versions.get(scope, 0)
            )
            self._minimum_versions.move_to_end(scope)
            if len(self._minimum_versions) > 4096:
                self._minimum_versions.popitem(last=False)
            for key, entry in self._entries.items():
                if isinstance(key, tuple) and key[0] == scope:
                    entry.retired = True

    async def aclose(self) -> None:
        """Close idle clients at shutdown; active leases close on their final release."""
        with self._lock:
            idle: list[Any] = []
            for key, entry in list(self._entries.items()):
                entry.retired = True
                if entry.active == 0:
                    idle.append(entry.client)
                    del self._entries[key]
        for client in idle:
            await self._close_client(client)

    def size(self) -> int:
        with self._lock:
            return len(self._entries)


def client_identity(
    *,
    scope: str,
    connection_version: int,
    api_key: str,
    base_url: str,
    timeout: float,
    allow_private: bool,
) -> tuple[object, ...]:
    """Return an opaque key without retaining plaintext credentials in the registry key."""
    fingerprint = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
    return (
        scope,
        connection_version,
        id(asyncio.get_running_loop()),
        fingerprint,
        base_url,
        timeout,
        allow_private,
    )


provider_client_registry = ProviderClientRegistry()
