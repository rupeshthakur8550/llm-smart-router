"""Adaptive intelligence layer: two-stage model reranking and safe query rewriting."""

from llm_playground.intelligence.model_ranker import (
    RANKING_VERSION,
    CandidateMetrics,
    ExecutionCandidate,
    RankedExecutionCandidate,
    RankedModelCandidate,
    RoutingWeights,
    rank_execution_candidates,
    rank_model_candidates,
    weights_for_profile,
    weights_for_task_and_profile,
)
from llm_playground.intelligence.provider_ranker import (
    ConnectionCandidate,
    RankedConnection,
    rank_provider_connections,
)
from llm_playground.intelligence.query_rewriter import RewriteResult, rewrite_query_adaptively

__all__ = [
    "RANKING_VERSION",
    "CandidateMetrics",
    "ConnectionCandidate",
    "ExecutionCandidate",
    "RankedConnection",
    "RankedExecutionCandidate",
    "RankedModelCandidate",
    "RewriteResult",
    "RoutingWeights",
    "rank_execution_candidates",
    "rank_model_candidates",
    "rank_provider_connections",
    "rewrite_query_adaptively",
    "weights_for_profile",
    "weights_for_task_and_profile",
]
