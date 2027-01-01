import hashlib
import json
import sys
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass

CACHE_SCHEMA_VERSION = "2026-12-v1"


@dataclass(slots=True)
class _CacheEntry:
    value: object
    expires_at: float
    size_bytes: int


class TTLCache:
    """Thread-safe bounded LRU + TTL cache with size limits."""

    def __init__(
        self,
        *,
        default_ttl_seconds: float = 300.0,
        max_entries: int = 1024,
        max_entry_bytes: int = 65_536,
    ) -> None:
        self._ttl = default_ttl_seconds
        self._max_entries = max_entries
        self._max_entry_bytes = max_entry_bytes
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, _CacheEntry] = OrderedDict()

    @staticmethod
    def make_key(
        *,
        tenant_id: str = "default",
        project_id: str = "default",
        authorization_scope: str = "",
        policy_fingerprint: str = "",
        connection_id: str = "",
        connection_version: int = 1,
        model: str,
        messages: list[dict[str, str]],
        temperature: float,
        max_tokens: int | None = None,
        prompt_version: str = "",
        rewrite_version: str = "",
        extra_params: dict[str, object] | None = None,
    ) -> str:
        payload = json.dumps(
            {
                "schema_version": CACHE_SCHEMA_VERSION,
                "tenant_id": tenant_id,
                "project_id": project_id,
                "authorization_scope": authorization_scope,
                "policy_fingerprint": policy_fingerprint,
                "connection_id": connection_id,
                "connection_version": connection_version,
                "model": model,
                "messages": messages,
                "temperature": float(temperature),
                "max_tokens": max_tokens,
                "prompt_version": prompt_version,
                "rewrite_version": rewrite_version,
                "extra_params": extra_params or {},
            },
            sort_keys=True,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def get(self, key: str) -> object | None:
        now = time.monotonic()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if entry.expires_at <= now:
                del self._entries[key]
                return None
            self._entries.move_to_end(key)
            return entry.value

    def set(self, key: str, value: object, *, ttl_seconds: float | None = None) -> None:
        size_bytes = sys.getsizeof(value)
        if size_bytes > self._max_entry_bytes:
            return
        ttl = ttl_seconds if ttl_seconds is not None else self._ttl
        now = time.monotonic()
        with self._lock:
            if key in self._entries:
                del self._entries[key]
            while len(self._entries) >= self._max_entries:
                self._entries.popitem(last=False)
            self._entries[key] = _CacheEntry(
                value=value,
                expires_at=now + ttl,
                size_bytes=size_bytes,
            )
