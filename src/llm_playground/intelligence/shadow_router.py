"""Shadow routing evaluation and versioned ranking configuration rollback (P3.10-P3.11)."""

from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass

from llm_playground.intelligence.model_ranker import (
    ExecutionCandidate,
    RankedExecutionCandidate,
    RoutingWeights,
    pareto_frontier,
    rank_execution_candidates,
)


@dataclass(frozen=True, slots=True)
class RankingConfig:
    """Immutable versioned ranking policy configuration."""

    version: str
    weights: RoutingWeights
    require_benchmark_evidence: bool = False
    pareto_enabled: bool = False


@dataclass(frozen=True, slots=True)
class ShadowComparison:
    """Privacy-preserving shadow decision comparison (zero extra upstream calls)."""

    active_version: str
    shadow_version: str
    active_model: str | None
    shadow_model: str | None
    disagreed: bool
    cost_delta_micro_usd: int | None
    quality_delta: float | None


class ShadowRouter:
    """Compares an experimental RankingConfig against the active config safely."""

    def __init__(self, active_config: RankingConfig) -> None:
        self._configs: dict[str, RankingConfig] = {active_config.version: active_config}
        self._active_version = active_config.version
        self._shadow_version: str | None = None
        self._history: deque[ShadowComparison] = deque(maxlen=256)
        self._lock = threading.Lock()

    @property
    def active_config(self) -> RankingConfig:
        with self._lock:
            return self._configs[self._active_version]

    def register_config(self, config: RankingConfig, *, set_shadow: bool = False) -> None:
        with self._lock:
            self._configs[config.version] = config
            if set_shadow:
                self._shadow_version = config.version

    def promote_version(self, version: str) -> RankingConfig:
        with self._lock:
            if version not in self._configs:
                raise KeyError(f"Unknown ranking config version: {version}")
            self._active_version = version
            return self._configs[version]

    def rollback_to(self, version: str) -> RankingConfig:
        """Deterministically roll back to a previously registered RankingConfig."""
        return self.promote_version(version)

    def _select(
        self,
        cfg: RankingConfig,
        *,
        task: str,
        tier: str,
        candidates: list[ExecutionCandidate],
        input_tokens: int,
        max_output_tokens: int,
        routing_profile: str,
    ) -> RankedExecutionCandidate | None:
        ranked = rank_execution_candidates(
            task=task,
            tier=tier,
            candidates=candidates,
            input_tokens=input_tokens,
            max_output_tokens=max_output_tokens,
            routing_profile=routing_profile,
            weights=cfg.weights,
            require_benchmark_evidence=cfg.require_benchmark_evidence,
        )
        if not ranked:
            return None
        if cfg.pareto_enabled:
            frontier = pareto_frontier(ranked)
            if frontier:
                return frontier[0]
        return ranked[0]

    def evaluate_shadow(
        self,
        *,
        task: str,
        tier: str,
        candidates: list[ExecutionCandidate],
        active_selected: RankedExecutionCandidate | None,
        input_tokens: int = 100,
        max_output_tokens: int = 512,
        routing_profile: str = "auto",
    ) -> ShadowComparison | None:
        """Evaluate shadow config without dispatching any upstream request."""
        with self._lock:
            shadow_ver = self._shadow_version
            active_ver = self._active_version
            shadow_cfg = self._configs.get(shadow_ver) if shadow_ver else None
        if shadow_cfg is None:
            return None

        shadow_selected = self._select(
            shadow_cfg,
            task=task,
            tier=tier,
            candidates=candidates,
            input_tokens=input_tokens,
            max_output_tokens=max_output_tokens,
            routing_profile=routing_profile,
        )
        active_model = active_selected.model_id if active_selected else None
        shadow_model = shadow_selected.model_id if shadow_selected else None
        cost_delta: int | None = None
        if (
            active_selected
            and shadow_selected
            and active_selected.maximum_cost_micro_usd is not None
            and shadow_selected.maximum_cost_micro_usd is not None
        ):
            cost_delta = (
                shadow_selected.maximum_cost_micro_usd - active_selected.maximum_cost_micro_usd
            )
        q_delta: float | None = None
        if active_selected and shadow_selected:
            q_delta = round(shadow_selected.quality_score - active_selected.quality_score, 4)

        comp = ShadowComparison(
            active_version=active_ver,
            shadow_version=shadow_cfg.version,
            active_model=active_model,
            shadow_model=shadow_model,
            disagreed=(active_model != shadow_model),
            cost_delta_micro_usd=cost_delta,
            quality_delta=q_delta,
        )
        with self._lock:
            self._history.append(comp)
        return comp

    def recent_comparisons(self) -> list[ShadowComparison]:
        with self._lock:
            return list(self._history)
