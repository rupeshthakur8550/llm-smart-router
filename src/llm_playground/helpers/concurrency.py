import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import HTTPException


class ConcurrencyLimiter:
    """Non-blocking bulkhead isolation for per-key and global concurrent requests."""

    def __init__(self, *, global_limit: int = 500) -> None:
        self._global_limit = global_limit
        self._lock = threading.Lock()
        self._global_active = 0
        self._key_active: dict[str, int] = {}

    @asynccontextmanager
    async def acquire(self, *, key: str, key_limit: int | None = None) -> AsyncIterator[None]:
        with self._lock:
            if self._global_active >= self._global_limit:
                raise HTTPException(
                    status_code=503,
                    detail="Gateway concurrency capacity reached.",
                )
            current_key = self._key_active.get(key, 0)
            if key_limit is not None and current_key >= key_limit:
                raise HTTPException(
                    status_code=429,
                    detail="Too many concurrent requests for this virtual key.",
                )
            self._global_active += 1
            self._key_active[key] = current_key + 1

        try:
            yield
        finally:
            with self._lock:
                self._global_active = max(0, self._global_active - 1)
                remaining = max(0, self._key_active.get(key, 1) - 1)
                if remaining == 0:
                    self._key_active.pop(key, None)
                else:
                    self._key_active[key] = remaining
