"""Optional deterministic response validation & candidate reranking (P6)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

_CODE_FENCE_RE = re.compile(r"```[\s\S]*?```")


@dataclass(frozen=True, slots=True)
class RerankCriteria:
    """Deterministic validation rules for response candidate reranking."""

    require_json: bool = False
    require_code_block: bool = False
    min_chars: int = 1
    forbidden_substrings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RerankResult:
    """Outcome of deterministic multi-candidate validation and reranking."""

    selected_index: int
    selected_content: str
    passed_validation: bool
    scores: tuple[float, ...]
    reason: str


def _score_candidate(content: str, criteria: RerankCriteria) -> tuple[bool, float]:
    stripped = content.strip()
    if len(stripped) < criteria.min_chars:
        return False, 0.0
    lowered = stripped.lower()
    if any(bad.lower() in lowered for bad in criteria.forbidden_substrings if bad):
        return False, 0.0

    score = min(1.0, len(stripped) / 200.0) * 0.2 + 0.5
    if criteria.require_json:
        try:
            json.loads(stripped)
            score += 0.3
        except json.JSONDecodeError:
            return False, 0.1
    if criteria.require_code_block:
        if _CODE_FENCE_RE.search(stripped):
            score += 0.3
        else:
            return False, 0.1
    return True, round(min(1.0, score), 4)


def validate_and_rerank_candidates(
    candidates: list[str],
    *,
    criteria: RerankCriteria | None = None,
) -> RerankResult:
    """Pick the highest-scoring candidate that satisfies deterministic validators."""
    if not candidates:
        return RerankResult(
            selected_index=-1,
            selected_content="",
            passed_validation=False,
            scores=(),
            reason="no_candidates",
        )
    rules = criteria or RerankCriteria()
    evaluated = [_score_candidate(c, rules) for c in candidates]
    scores = tuple(s for _, s in evaluated)

    passing = [(idx, s) for idx, (ok, s) in enumerate(evaluated) if ok]
    if passing:
        best_idx, _ = max(passing, key=lambda item: item[1])
        return RerankResult(
            selected_index=best_idx,
            selected_content=candidates[best_idx],
            passed_validation=True,
            scores=scores,
            reason="selected_highest_valid_candidate",
        )

    best_idx = max(range(len(scores)), key=lambda i: scores[i])
    return RerankResult(
        selected_index=best_idx,
        selected_content=candidates[best_idx],
        passed_validation=False,
        scores=scores,
        reason="fallback_no_candidate_passed_validation",
    )
