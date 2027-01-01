"""Policy-aware, tenant-isolated local semantic response cache (P6)."""

from __future__ import annotations

import math
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass

_TOKEN_RE = re.compile(r"[a-z0-9_]+")
_NUMBER_RE = re.compile(r"\b\d+(?:\.\d+)?\b")


def _normalized_vector(text: str) -> dict[str, float]:
    """Build an L2-normalized local bag-of-tokens + char-trigram vector ($0 external cost)."""
    lowered = text.lower().strip()
    tokens = _TOKEN_RE.findall(lowered)
    counts: dict[str, float] = {}
    for tok in tokens:
        counts[f"w:{tok}"] = counts.get(f"w:{tok}", 0.0) + 1.5
    compact = re.sub(r"\s+", " ", lowered)
    for i in range(max(0, len(compact) - 2)):
        tri = compact[i : i + 3]
        counts[f"c:{tri}"] = counts.get(f"c:{tri}", 0.0) + 0.5
    norm = math.sqrt(sum(v * v for v in counts.values()))
    if norm <= 0.0:
        return {}
    return {k: v / norm for k, v in counts.items()}


def _cosine(a: dict[str, float], b: dict[str, float]) -> float:
    if not a or not b:
        return 0.0
    if len(a) > len(b):
        a, b = b, a
    return sum(val * b.get(k, 0.0) for k, val in a.items())


@dataclass(frozen=True, slots=True)
class SemanticScope:
    """Strict isolation partition for semantic cache entries."""

    tenant_id: str
    project_id: str
    authorization_scope: str
    effective_policy_fingerprint: str
    model: str
    routing_profile: str


@dataclass(slots=True)
class _SemanticEntry:
    scope: SemanticScope
    query_text: str
    vector: dict[str, float]
    numbers: tuple[str, ...]
    response: object
    expires_at: float


class SemanticResponseCache:
    """Bounded, thread-safe, tenant/policy-isolated semantic response cache."""

    def __init__(
        self,
        *,
        max_entries: int = 512,
        default_ttl_seconds: float = 300.0,
        similarity_threshold: float = 0.88,
    ) -> None:
        self._max_entries = max(1, max_entries)
        self._ttl = max(1.0, default_ttl_seconds)
        self._threshold = max(0.5, min(0.999, similarity_threshold))
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, _SemanticEntry] = OrderedDict()

    def lookup(
        self,
        *,
        scope: SemanticScope,
        query_text: str,
        threshold: float | None = None,
    ) -> tuple[object | None, float]:
        """Return (cached_response, best_similarity) within the exact isolation scope."""
        vec = _normalized_vector(query_text)
        if not vec:
            return None, 0.0
        q_nums = tuple(sorted(_NUMBER_RE.findall(query_text)))
        cutoff = self._threshold if threshold is None else threshold
        now = time.monotonic()

        best_key: str | None = None
        best_sim = 0.0
        best_resp: object | None = None

        with self._lock:
            expired = [k for k, e in self._entries.items() if e.expires_at <= now]
            for k in expired:
                del self._entries[k]

            for key, entry in self._entries.items():
                if entry.scope != scope:
                    continue
                # Never reuse answers across prompts with different numeric constraints.
                if entry.numbers != q_nums:
                    continue
                sim = _cosine(vec, entry.vector)
                if sim >= cutoff and sim > best_sim:
                    best_sim = sim
                    best_key = key
                    best_resp = entry.response

            if best_key is not None:
                self._entries.move_to_end(best_key)
                return best_resp, round(best_sim, 4)
        return None, round(best_sim, 4)

    def store(
        self,
        *,
        cache_key: str,
        scope: SemanticScope,
        query_text: str,
        response: object,
        ttl_seconds: float | None = None,
    ) -> None:
        """Store a response under its strict tenant/policy/model scope."""
        vec = _normalized_vector(query_text)
        if not vec:
            return
        ttl = self._ttl if ttl_seconds is None else max(1.0, ttl_seconds)
        entry = _SemanticEntry(
            scope=scope,
            query_text=query_text,
            vector=vec,
            numbers=tuple(sorted(_NUMBER_RE.findall(query_text))),
            response=response,
            expires_at=time.monotonic() + ttl,
        )
        with self._lock:
            self._entries[cache_key] = entry
            self._entries.move_to_end(cache_key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def size(self) -> int:
        with self._lock:
            return len(self._entries)
