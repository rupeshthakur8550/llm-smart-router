import threading
import time
from dataclasses import dataclass


@dataclass(slots=True)
class _Bucket:
    tokens: float
    last_refill: float


class TokenBucketLimiter:
    """Thread-safe Token Bucket rate limiter supporting burst capacity and RPM refill."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[str, _Bucket] = {}

    def consume(
        self,
        *,
        bucket_key: str,
        rpm_limit: int,
        burst_capacity: int | None = None,
        cost: float = 1.0,
    ) -> tuple[bool, float]:
        """Attempt to consume tokens. Returns (allowed, retry_after_seconds)."""
        if rpm_limit <= 0:
            return False, 60.0

        capacity = float(max(burst_capacity or rpm_limit, 1))
        refill_per_sec = float(rpm_limit) / 60.0
        now = time.monotonic()

        with self._lock:
            bucket = self._buckets.get(bucket_key)
            if bucket is None:
                bucket = _Bucket(tokens=capacity, last_refill=now)
                self._buckets[bucket_key] = bucket
            else:
                elapsed = max(0.0, now - bucket.last_refill)
                bucket.tokens = min(capacity, bucket.tokens + elapsed * refill_per_sec)
                bucket.last_refill = now

            if bucket.tokens >= cost:
                bucket.tokens -= cost
                return True, 0.0

            deficit = cost - bucket.tokens
            retry_after = max(1.0, deficit / refill_per_sec)
            return False, retry_after

    def prune_idle(self, *, max_idle_seconds: float = 3600.0) -> int:
        """Drop buckets untouched for `max_idle_seconds`, bounding memory under many keys/users.

        After an hour idle, any sane bucket has fully refilled, so a dropped bucket is
        recreated at capacity on next use — the same state. Returns the count removed.

        ponytail: a very large burst_capacity with a tiny rpm_limit may not have refilled
        to the brim in an hour, so eviction is then slightly lenient (a fresh full bucket).
        Acceptable; raise max_idle_seconds if that edge matters for your limits.
        """
        cutoff = time.monotonic() - max_idle_seconds
        with self._lock:
            stale = [key for key, b in self._buckets.items() if b.last_refill < cutoff]
            for key in stale:
                del self._buckets[key]
        return len(stale)
