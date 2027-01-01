from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True, slots=True)
class ConnectionCandidate:
    """Health and latency snapshot for one saved connection serving a target model."""

    connection_id: UUID
    provider_code: str
    connection_status: str = "connected"
    last_test_latency_ms: int | None = None
    circuit_state: str = "CLOSED"


@dataclass(frozen=True, slots=True)
class RankedConnection:
    """Scored provider connection for multi-connection selection."""

    connection_id: UUID
    provider_code: str
    score: float
    reason: str


def rank_provider_connections(candidates: list[ConnectionCandidate]) -> list[RankedConnection]:
    """Rank connections by circuit health, connection status, and probe latency."""
    if not candidates:
        return []

    ranked: list[RankedConnection] = []
    for cand in candidates:
        if cand.circuit_state == "OPEN":
            health = 0.0
        elif cand.circuit_state == "HALF_OPEN":
            health = 0.55
        else:
            health = 1.0

        status_bonus = 1.0 if cand.connection_status == "connected" else 0.70
        latency_score = (
            1.0 / (1.0 + max(0, cand.last_test_latency_ms) / 1500.0)
            if cand.last_test_latency_ms is not None
            else 0.70
        )
        score = 0.55 * health + 0.20 * status_bonus + 0.25 * latency_score
        reason = (
            f"circuit={cand.circuit_state} status={cand.connection_status} "
            f"latency_ms={cand.last_test_latency_ms}"
        )
        ranked.append(
            RankedConnection(
                connection_id=cand.connection_id,
                provider_code=cand.provider_code,
                score=round(score, 6),
                reason=reason,
            )
        )

    ranked.sort(key=lambda item: (item.score, str(item.connection_id)), reverse=True)
    return ranked
