"""Bounded, quality-floor-safe contextual bandit explorer (P6)."""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass
from uuid import UUID

from llm_playground.intelligence.model_ranker import RankedExecutionCandidate


@dataclass(slots=True)
class _ArmStats:
    pulls: int = 0
    reward_sum: float = 0.0


class ContextualBanditRouter:
    """UCB1 bounded explorer operating strictly over already-eligible candidates.

    Disabled by default (`exploration_rate=0.0`). Never bypasses eligibility,
    quality floors, or budget reservations.
    """

    def __init__(
        self,
        *,
        exploration_rate: float = 0.0,
        max_exploration_bonus: float = 0.15,
    ) -> None:
        self._exploration_rate = max(0.0, min(1.0, exploration_rate))
        self._max_bonus = max(0.0, min(0.5, max_exploration_bonus))
        self._lock = threading.Lock()
        self._arms: dict[tuple[str, str, UUID], _ArmStats] = {}
        self._task_pulls: dict[str, int] = {}

    def record_outcome(
        self,
        *,
        task: str,
        model_id: str,
        connection_id: UUID,
        success: bool,
        latency_ms: float,
    ) -> None:
        """Record bounded reward in [0, 1] for an observed execution."""
        lat_penalty = min(0.4, max(0.0, latency_ms / 10_000.0))
        reward = max(0.0, (1.0 - lat_penalty) if success else 0.0)
        key = (task, model_id, connection_id)
        with self._lock:
            arm = self._arms.setdefault(key, _ArmStats())
            arm.pulls += 1
            arm.reward_sum += reward
            self._task_pulls[task] = self._task_pulls.get(task, 0) + 1

    def select_candidate(
        self,
        *,
        task: str,
        candidates: list[RankedExecutionCandidate],
    ) -> RankedExecutionCandidate:
        """Return an eligible candidate using bounded UCB1 bonus over `final_score`."""
        if not candidates:
            raise ValueError("candidates must not be empty")
        if self._exploration_rate <= 0.0 or len(candidates) == 1:
            return candidates[0]

        with self._lock:
            total = max(1, self._task_pulls.get(task, 0))
            best_cand = candidates[0]
            best_ucb = -1.0
            for cand in candidates:
                if not cand.meets_quality_floor:
                    continue
                arm = self._arms.get((task, cand.model_id, cand.connection_id))
                if arm is None or arm.pulls == 0:
                    bonus = self._max_bonus * self._exploration_rate
                    mean_r = cand.final_score
                else:
                    raw_bonus = math.sqrt(2.0 * math.log(total + 1) / arm.pulls)
                    bonus = min(self._max_bonus, raw_bonus * self._exploration_rate * 0.25)
                    mean_r = (arm.reward_sum / arm.pulls) * 0.3 + cand.final_score * 0.7
                score = mean_r + bonus
                if score > best_ucb:
                    best_ucb = score
                    best_cand = cand
            return best_cand
