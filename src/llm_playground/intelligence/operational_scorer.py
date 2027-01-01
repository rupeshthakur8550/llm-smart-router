"""Bounded in-memory dynamic operational performance scoring (P3.9).

Tracks fast-changing connection health (EWMA latency, TTFT, timeout rate,
operational success rate) separately from slow-changing semantic model quality.
Zero synchronous DB writes or extra Redis round trips in the hot path.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from dataclasses import dataclass


@dataclass(slots=True)
class ConnectionOperationalStats:
    """Bounded rolling operational metrics for one (tenant_id, connection_id)."""

    sample_count: int = 0
    ewma_latency_ms: float = 0.0
    ewma_ttft_ms: float = 0.0
    ewma_success_rate: float = 1.0
    ewma_timeout_rate: float = 0.0
    updated_at: float = 0.0


class OperationalTelemetryTracker:
    """Thread-safe, bounded LRU tracker for connection-level operational telemetry."""

    def __init__(
        self,
        *,
        alpha: float = 0.20,
        max_entries: int = 2048,
        ttl_seconds: float = 300.0,
        min_samples: int = 3,
    ) -> None:
        self._alpha = alpha
        self._max_entries = max(1, max_entries)
        self._ttl = ttl_seconds
        self._min_samples = min_samples
        self._stats: OrderedDict[str, ConnectionOperationalStats] = OrderedDict()
        self._lock = threading.Lock()

    def record_outcome(
        self,
        key: str,
        *,
        latency_ms: float,
        ttft_ms: float | None = None,
        success: bool = True,
        timed_out: bool = False,
        client_cancelled: bool = False,
        client_validation_error: bool = False,
    ) -> None:
        """Record an upstream attempt outcome; ignores client cancellations/4xx errors."""
        if client_cancelled or client_validation_error:
            return
        lat = max(0.0, min(latency_ms, 120_000.0))
        ttft = max(0.0, min(ttft_ms, 120_000.0)) if ttft_ms is not None else lat
        succ_val = 1.0 if success else 0.0
        to_val = 1.0 if timed_out else 0.0
        now = time.monotonic()

        with self._lock:
            entry = self._stats.get(key)
            if entry is None or (now - entry.updated_at) > self._ttl:
                entry = ConnectionOperationalStats(
                    sample_count=1,
                    ewma_latency_ms=lat,
                    ewma_ttft_ms=ttft,
                    ewma_success_rate=succ_val,
                    ewma_timeout_rate=to_val,
                    updated_at=now,
                )
            else:
                a = self._alpha
                entry.sample_count += 1
                entry.ewma_latency_ms = (1.0 - a) * entry.ewma_latency_ms + a * lat
                entry.ewma_ttft_ms = (1.0 - a) * entry.ewma_ttft_ms + a * ttft
                entry.ewma_success_rate = (1.0 - a) * entry.ewma_success_rate + a * succ_val
                entry.ewma_timeout_rate = (1.0 - a) * entry.ewma_timeout_rate + a * to_val
                entry.updated_at = now
                self._stats.move_to_end(key)

            self._stats[key] = entry
            while len(self._stats) > self._max_entries:
                self._stats.popitem(last=False)

    def get_metrics(self, key: str) -> ConnectionOperationalStats | None:
        """Return fresh stats only if sample_count >= min_samples (conservative cold-start)."""
        now = time.monotonic()
        with self._lock:
            entry = self._stats.get(key)
            if entry is None or (now - entry.updated_at) > self._ttl:
                return None
            if entry.sample_count < self._min_samples:
                return None
            return ConnectionOperationalStats(
                sample_count=entry.sample_count,
                ewma_latency_ms=round(entry.ewma_latency_ms, 2),
                ewma_ttft_ms=round(entry.ewma_ttft_ms, 2),
                ewma_success_rate=round(entry.ewma_success_rate, 4),
                ewma_timeout_rate=round(entry.ewma_timeout_rate, 4),
                updated_at=entry.updated_at,
            )
