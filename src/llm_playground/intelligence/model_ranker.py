import math
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from llm_playground.api.capabilities import get_model_capabilities
from llm_playground.helpers.pricing import (
    PRICE_VERSION,
    calculate_cost_micro_usd,
    get_model_price,
    has_known_pricing,
)

RANKING_VERSION = "2026-12-v1"


@dataclass(frozen=True, slots=True)
class RoutingWeights:
    """Configurable weighted scoring policy with a minimum quality floor."""

    quality: float = 0.40
    cost: float = 0.25
    latency: float = 0.15
    reliability: float = 0.15
    capability: float = 0.05
    min_quality_score: float = 0.70

    def normalized(self) -> "RoutingWeights":
        total = self.quality + self.cost + self.latency + self.reliability + self.capability
        if total <= 0:
            return RoutingWeights()
        return RoutingWeights(
            quality=self.quality / total,
            cost=self.cost / total,
            latency=self.latency / total,
            reliability=self.reliability / total,
            capability=self.capability / total,
            min_quality_score=self.min_quality_score,
        )


_PROFILE_WEIGHTS: dict[str, RoutingWeights] = {
    "auto": RoutingWeights(),
    "fast": RoutingWeights(
        quality=0.25,
        cost=0.15,
        latency=0.45,
        reliability=0.10,
        capability=0.05,
        min_quality_score=0.65,
    ),
    "economy": RoutingWeights(
        quality=0.25,
        cost=0.50,
        latency=0.10,
        reliability=0.10,
        capability=0.05,
        min_quality_score=0.65,
    ),
    "quality": RoutingWeights(
        quality=0.65,
        cost=0.05,
        latency=0.10,
        reliability=0.15,
        capability=0.05,
        min_quality_score=0.80,
    ),
    "reasoning": RoutingWeights(
        quality=0.60,
        cost=0.05,
        latency=0.05,
        reliability=0.15,
        capability=0.15,
        min_quality_score=0.80,
    ),
    "private": RoutingWeights(),
    "raw": RoutingWeights(),
}


def weights_for_profile(profile: str) -> RoutingWeights:
    """Return normalized RoutingWeights for an adaptive inference profile."""
    return _PROFILE_WEIGHTS.get(profile, RoutingWeights())


@dataclass(frozen=True, slots=True)
class CandidateMetrics:
    """Observed and catalog metrics for one eligible model candidate."""

    model_id: str
    access_status: str = "VERIFIED"
    last_test_latency_ms: int | None = None
    circuit_state: str = "CLOSED"


@dataclass(frozen=True, slots=True)
class RankedModelCandidate:
    """Explainable two-stage ranking output for an eligible model."""

    model_id: str
    score: float
    quality: float
    cost_efficiency: float
    latency_score: float
    reliability: float
    capability_fit: float
    meets_quality_floor: bool
    reason: str


def _quality_for_tier(model_id: str, tier: str) -> float:
    caps = get_model_capabilities(model_id)
    if tier == "code":
        return min(1.0, max(0.0, caps.code_score / 100.0))
    if tier == "reasoning":
        return min(1.0, max(0.0, caps.reasoning_score / 100.0))
    if tier == "economy":
        return min(1.0, max(0.0, max(caps.code_score, caps.reasoning_score) / 100.0))
    return min(1.0, max(0.0, (caps.code_score + caps.reasoning_score) / 200.0))


def _capability_fit(model_id: str, tier: str) -> float:
    caps = get_model_capabilities(model_id)
    if tier == "reasoning":
        return 1.0 if caps.reasoning else 0.70
    if tier == "code":
        return 1.0 if caps.code_score >= 80 else 0.75
    return 1.0 if caps.supports_chat else 0.0


def rank_model_candidates(
    *,
    tier: str,
    candidates: list[CandidateMetrics],
    weights: RoutingWeights | None = None,
) -> list[RankedModelCandidate]:
    """Two-stage quality-constrained weighted scoring over eligible model candidates."""
    if not candidates:
        return []
    w = (weights or RoutingWeights()).normalized()
    ranked: list[RankedModelCandidate] = []

    for cand in candidates:
        quality = _quality_for_tier(cand.model_id, tier)
        price = get_model_price(cand.model_id)
        blended_micro = price.input_micro_per_million + price.output_micro_per_million
        cost_eff = 1.0 / (1.0 + blended_micro / 4_000_000.0)
        latency_score = (
            1.0 / (1.0 + max(0, cand.last_test_latency_ms) / 1500.0)
            if cand.last_test_latency_ms is not None
            else 0.70
        )
        if cand.circuit_state == "OPEN":
            reliability = 0.0
        elif cand.circuit_state == "HALF_OPEN":
            reliability = 0.60
        elif cand.access_status == "VERIFIED":
            reliability = 1.0
        else:
            reliability = 0.50
        cap_fit = _capability_fit(cand.model_id, tier)
        meets_floor = quality >= w.min_quality_score

        score = (
            w.quality * quality
            + w.cost * cost_eff
            + w.latency * latency_score
            + w.reliability * reliability
            + w.capability * cap_fit
        )
        reason = (
            f"tier={tier} q={quality:.2f} c={cost_eff:.2f} "
            f"l={latency_score:.2f} r={reliability:.2f} floor={meets_floor}"
        )
        ranked.append(
            RankedModelCandidate(
                model_id=cand.model_id,
                score=round(score, 6),
                quality=round(quality, 4),
                cost_efficiency=round(cost_eff, 4),
                latency_score=round(latency_score, 4),
                reliability=round(reliability, 4),
                capability_fit=round(cap_fit, 4),
                meets_quality_floor=meets_floor,
                reason=reason,
            )
        )

    ranked.sort(
        key=lambda item: (item.meets_quality_floor, item.score, item.model_id),
        reverse=True,
    )
    return ranked


_TASK_WEIGHTS: dict[str, RoutingWeights] = {
    "coding_debug": RoutingWeights(
        quality=0.55,
        cost=0.10,
        latency=0.10,
        reliability=0.10,
        capability=0.15,
        min_quality_score=0.75,
    ),
    "deep_reasoning_math": RoutingWeights(
        quality=0.65,
        cost=0.10,
        latency=0.05,
        reliability=0.10,
        capability=0.10,
        min_quality_score=0.80,
    ),
    "structured_json_extract": RoutingWeights(
        quality=0.45,
        cost=0.15,
        latency=0.10,
        reliability=0.10,
        capability=0.20,
        min_quality_score=0.75,
    ),
    "text_summary_qa": RoutingWeights(
        quality=0.40,
        cost=0.30,
        latency=0.15,
        reliability=0.10,
        capability=0.05,
        min_quality_score=0.70,
    ),
    "trivial_chitchat": RoutingWeights(
        quality=0.30,
        cost=0.35,
        latency=0.25,
        reliability=0.05,
        capability=0.05,
        min_quality_score=0.65,
    ),
}


def weights_for_task_and_profile(task: str, profile: str) -> RoutingWeights:
    """Select RoutingWeights: explicit non-auto profile overrides task defaults."""
    if profile != "auto" and profile in _PROFILE_WEIGHTS:
        return _PROFILE_WEIGHTS[profile]
    return _TASK_WEIGHTS.get(task, RoutingWeights())


@dataclass(frozen=True, slots=True)
class ExecutionCandidate:
    """Combined model-connection candidate for joint P1.3 scoring."""

    model_id: str
    connection_id: UUID
    connection_version: int
    provider_code: str
    model_version: str = "v1"
    connection_status: str = "connected"
    access_status: str = "VERIFIED"
    last_test_latency_ms: int | None = None
    verified_at: datetime | None = None
    circuit_state: str = "CLOSED"
    capability_version: str = "v1"
    benchmark_quality_score: float | None = None
    benchmark_confidence_lb: float | None = None
    benchmark_sample_count: int = 0
    benchmark_latency_p95_ms: int | None = None
    benchmark_success_rate: float | None = None
    benchmark_is_fresh: bool = False


@dataclass(frozen=True, slots=True)
class RankedExecutionCandidate:
    """Scored, explainable (model_id, connection_id) execution candidate."""

    model_id: str
    connection_id: UUID
    connection_version: int
    provider_code: str
    capability_version: str
    pricing_version: str
    estimated_input_tokens: int
    maximum_output_tokens: int
    maximum_cost_micro_usd: int | None
    quality_score: float
    cost_score: float
    latency_score: float
    reliability_score: float
    capability_score: float
    penalty: float
    final_score: float
    meets_quality_floor: bool
    selection_reason: str


def rank_execution_candidates(
    *,
    task: str,
    tier: str,
    candidates: list[ExecutionCandidate],
    input_tokens: int = 100,
    max_output_tokens: int = 512,
    routing_profile: str = "auto",
    weights: RoutingWeights | None = None,
    ttl_seconds: int = 86_400,
    now: datetime | None = None,
    require_benchmark_evidence: bool = False,
) -> list[RankedExecutionCandidate]:
    """Score eligible (model_id, connection_id) pairs jointly with bounded penalties."""
    if not candidates:
        return []
    w = (weights or weights_for_task_and_profile(task, routing_profile)).normalized()
    ref_now = now or datetime.now(UTC)
    ranked: list[RankedExecutionCandidate] = []

    for cand in candidates:
        if cand.circuit_state == "OPEN":
            continue
        if cand.benchmark_confidence_lb is not None and not math.isfinite(
            cand.benchmark_confidence_lb
        ):
            continue
        prior_quality = _quality_for_tier(cand.model_id, tier)
        has_benchmark = (
            cand.benchmark_is_fresh
            and cand.benchmark_confidence_lb is not None
            and cand.benchmark_sample_count > 0
            and math.isfinite(cand.benchmark_confidence_lb)
        )
        if has_benchmark and cand.benchmark_confidence_lb is not None:
            alpha = min(1.0, cand.benchmark_sample_count / 20.0)
            # Eligibility quality NEVER borrows from heuristic priors.
            eligibility_quality = cand.benchmark_confidence_lb
            # Soft ranking quality blends conservatively toward prior when sample_count < 20.
            quality = min(
                1.0,
                max(0.0, alpha * cand.benchmark_confidence_lb + (1.0 - alpha) * prior_quality),
            )
            evidence_src = f"benchmark(n={cand.benchmark_sample_count})"
        else:
            eligibility_quality = prior_quality
            quality = prior_quality
            evidence_src = "prior"

        known_price = has_known_pricing(cand.model_id)
        req_cost = calculate_cost_micro_usd(
            model_id=cand.model_id,
            prompt_tokens=max(1, input_tokens),
            completion_tokens=max(0, max_output_tokens),
        )
        # Normalize request cost: $0.01 (10_000 micro_usd) -> 0.50 cost_score
        cost_score = 1.0 / (1.0 + max(0, req_cost) / 10_000.0)
        obs_latency = (
            cand.last_test_latency_ms
            if cand.last_test_latency_ms is not None
            else (cand.benchmark_latency_p95_ms if has_benchmark else None)
        )
        latency_score = (
            1.0 / (1.0 + max(0, obs_latency) / 1500.0) if obs_latency is not None else 0.65
        )
        if cand.circuit_state == "HALF_OPEN":
            reliability = 0.60
        elif cand.access_status == "VERIFIED" and cand.connection_status == "connected":
            reliability = 1.0
        elif cand.access_status == "VERIFIED":
            reliability = 0.85
        else:
            reliability = 0.50
        if has_benchmark and cand.benchmark_success_rate is not None:
            reliability = round(reliability * min(1.0, max(0.0, cand.benchmark_success_rate)), 6)
        cap_fit = _capability_fit(cand.model_id, tier)

        # Bounded soft penalties: uncertainty + staleness + load
        p_uncertainty = (
            (0.04 if obs_latency is None else 0.0)
            + (0.03 if not known_price else 0.0)
            + (0.03 if not has_benchmark else 0.0)
        )
        p_staleness = 0.0
        if cand.verified_at is not None and ttl_seconds > 0:
            v_at = (
                cand.verified_at
                if cand.verified_at.tzinfo
                else cand.verified_at.replace(tzinfo=UTC)
            )
            age_ratio = min(1.0, max(0.0, (ref_now - v_at).total_seconds() / ttl_seconds))
            p_staleness = round(0.08 * age_ratio, 6)
        p_load = 0.05 if cand.circuit_state == "HALF_OPEN" else 0.0
        penalty = p_uncertainty + p_staleness + p_load

        metrics = (quality, cost_score, latency_score, reliability, cap_fit, penalty)
        if not all(math.isfinite(m) for m in metrics):
            continue

        base = (
            w.quality * quality
            + w.cost * cost_score
            + w.latency * latency_score
            + w.reliability * reliability
            + w.capability * cap_fit
        )
        final_score = round(base - penalty, 6)
        meets_floor = (eligibility_quality >= w.min_quality_score) and (
            (has_benchmark and cand.benchmark_sample_count >= 1) or not require_benchmark_evidence
        )
        reason = (
            f"task={task} profile={routing_profile} src={evidence_src} "
            f"q={quality:.2f} c={cost_score:.2f} "
            f"l={latency_score:.2f} r={reliability:.2f} pen={penalty:.3f} floor={meets_floor}"
        )
        ranked.append(
            RankedExecutionCandidate(
                model_id=cand.model_id,
                connection_id=cand.connection_id,
                connection_version=cand.connection_version,
                provider_code=cand.provider_code,
                capability_version=cand.capability_version,
                pricing_version=PRICE_VERSION,
                estimated_input_tokens=input_tokens,
                maximum_output_tokens=max_output_tokens,
                maximum_cost_micro_usd=req_cost if known_price else None,
                quality_score=round(quality, 4),
                cost_score=round(cost_score, 4),
                latency_score=round(latency_score, 4),
                reliability_score=round(reliability, 4),
                capability_score=round(cap_fit, 4),
                penalty=round(penalty, 4),
                final_score=final_score,
                meets_quality_floor=meets_floor,
                selection_reason=reason,
            )
        )

    ranked.sort(
        key=lambda item: (
            item.meets_quality_floor,
            item.final_score,
            item.model_id,
            str(item.connection_id),
        ),
        reverse=True,
    )
    return ranked


def pareto_frontier(
    candidates: list[RankedExecutionCandidate],
) -> list[RankedExecutionCandidate]:
    """Return non-dominated eligible candidates across (quality, cost, latency) (P3.8).

    A candidate A dominates B if A meets the quality floor, A.quality_score >= B.quality_score,
    A.cost <= B.cost, A.latency_score >= B.latency_score, and at least one is strictly better.
    """
    eligible = [c for c in candidates if c.meets_quality_floor]
    frontier: list[RankedExecutionCandidate] = []
    for cand in eligible:
        c_cost = cand.maximum_cost_micro_usd if cand.maximum_cost_micro_usd is not None else 10**12
        dominated = False
        for other in eligible:
            if other is cand:
                continue
            o_cost = (
                other.maximum_cost_micro_usd if other.maximum_cost_micro_usd is not None else 10**12
            )
            no_worse = (
                other.quality_score >= cand.quality_score
                and o_cost <= c_cost
                and other.latency_score >= cand.latency_score
            )
            strictly_better = (
                other.quality_score > cand.quality_score
                or o_cost < c_cost
                or other.latency_score > cand.latency_score
            )
            if no_worse and strictly_better:
                dominated = True
                break
        if not dominated:
            frontier.append(cand)
    return frontier


@dataclass(frozen=True, slots=True)
class RoutingBaselineComparison:
    """Comparison of routing strategies against fixed baselines (P3.8)."""

    premium_model: str | None
    premium_cost_micro_usd: int | None
    economy_model: str | None
    economy_cost_micro_usd: int | None
    pareto_selected_model: str | None
    pareto_cost_micro_usd: int | None
    pareto_quality: float | None
    cost_savings_vs_premium_pct: float


def compare_routing_baselines(
    ranked: list[RankedExecutionCandidate],
) -> RoutingBaselineComparison:
    """Compare Pareto-selected candidate against fixed premium and economy baselines."""
    if not ranked:
        return RoutingBaselineComparison(None, None, None, None, None, None, None, 0.0)
    by_quality = sorted(ranked, key=lambda c: (c.quality_score, c.final_score), reverse=True)
    by_cost = sorted(
        ranked,
        key=lambda c: (
            c.maximum_cost_micro_usd if c.maximum_cost_micro_usd is not None else 10**12,
            -c.quality_score,
        ),
    )
    frontier = pareto_frontier(ranked)
    selected = frontier[0] if frontier else ranked[0]
    prem = by_quality[0]
    econ = by_cost[0]
    savings = 0.0
    if (
        prem.maximum_cost_micro_usd
        and selected.maximum_cost_micro_usd is not None
        and prem.maximum_cost_micro_usd > 0
    ):
        savings = round(
            max(0.0, 1.0 - (selected.maximum_cost_micro_usd / prem.maximum_cost_micro_usd)) * 100.0,
            2,
        )
    return RoutingBaselineComparison(
        premium_model=prem.model_id,
        premium_cost_micro_usd=prem.maximum_cost_micro_usd,
        economy_model=econ.model_id,
        economy_cost_micro_usd=econ.maximum_cost_micro_usd,
        pareto_selected_model=selected.model_id,
        pareto_cost_micro_usd=selected.maximum_cost_micro_usd,
        pareto_quality=selected.quality_score,
        cost_savings_vs_premium_pct=savings,
    )
