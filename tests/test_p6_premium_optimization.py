"""Tests for P6 Premium Optimization: semantic cache, response reranker, and bandit explorer."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from fastapi.responses import Response

from llm_playground.api.base import ChatCompletionResult, DiscoveredModel
from llm_playground.config import Settings
from llm_playground.dao.base import CapabilityVerificationRecord, ConnectionRecord
from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database
from llm_playground.helpers.circuit_breaker import ProviderCircuitBreaker
from llm_playground.helpers.concurrency import ConcurrencyLimiter
from llm_playground.helpers.fair_scheduler import WeightedDeficitScheduler, WorkloadIsolationGuard
from llm_playground.helpers.observability import ObservabilityManager
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.response_cache import TTLCache
from llm_playground.helpers.security import CredentialCipher
from llm_playground.intelligence.bandit_router import ContextualBanditRouter
from llm_playground.intelligence.model_ranker import RankedExecutionCandidate
from llm_playground.intelligence.response_reranker import (
    RerankCriteria,
    validate_and_rerank_candidates,
)
from llm_playground.intelligence.semantic_cache import SemanticResponseCache, SemanticScope
from llm_playground.routers.completions import create_chat_completion
from llm_playground.schemas.completions import ChatCompletionRequest, ChatMessage
from llm_playground.schemas.keys import VirtualKeyCreateRequest
from llm_playground.services.connection_service import ConnectionService
from llm_playground.services.governance_service import GovernanceService
from llm_playground.services.inference_service import InferenceService


def test_semantic_cache_hits_paraphrase_and_isolates_tenants_and_numbers() -> None:
    cache = SemanticResponseCache(
        max_entries=2, default_ttl_seconds=60.0, similarity_threshold=0.80
    )
    scope_a = SemanticScope(
        tenant_id="tenant-a",
        project_id="proj-1",
        authorization_scope="key-1",
        effective_policy_fingerprint="fp-1",
        model="gpt-4o-mini",
        routing_profile="auto",
    )
    cache.store(
        cache_key="k1",
        scope=scope_a,
        query_text="Explain why Redis connection pools time out under high load",
        response="cached-answer",
    )

    hit, sim = cache.lookup(
        scope=scope_a,
        query_text="Explain why Redis connection pools time out under high load!",
    )
    assert hit == "cached-answer" and sim >= 0.80

    # Cross-tenant, cross-key, or different policy fingerprint must NEVER hit
    other_tenant = replace(scope_a, tenant_id="tenant-b")
    other_fp = replace(scope_a, effective_policy_fingerprint="fp-2")
    assert (
        cache.lookup(scope=other_tenant, query_text="Explain why Redis connection pools time out")[
            0
        ]
        is None
    )
    assert (
        cache.lookup(scope=other_fp, query_text="Explain why Redis connection pools time out")[0]
        is None
    )

    # Numeric constraint guard: different numbers must miss
    cache.store(
        cache_key="k2",
        scope=scope_a,
        query_text="List top 3 causes of OOM",
        response="top-3",
    )
    assert cache.lookup(scope=scope_a, query_text="List top 5 causes of OOM")[0] is None

    # Bounded LRU capacity (max_entries=2)
    cache.store(cache_key="k3", scope=scope_a, query_text="Another distinct topic", response="r3")
    assert cache.size() == 2


def test_response_reranker_selects_valid_json_and_code_candidates() -> None:
    res = validate_and_rerank_candidates(
        ["Here is some prose", '{"status": "ok", "count": 2}', "{broken"],
        criteria=RerankCriteria(require_json=True),
    )
    assert res.passed_validation is True
    assert res.selected_index == 1

    code_res = validate_and_rerank_candidates(
        ["no code here", "```python\nprint('hi')\n```"],
        criteria=RerankCriteria(require_code_block=True, forbidden_substrings=("sk-secret",)),
    )
    assert code_res.passed_validation is True
    assert code_res.selected_index == 1


def test_contextual_bandit_respects_quality_floor_and_exploration_rate() -> None:
    c1_id = uuid4()
    c2_id = uuid4()
    c3_id = uuid4()

    def _cand(mid: str, cid, score: float, floor: bool = True) -> RankedExecutionCandidate:  # type: ignore[no-untyped-def]
        return RankedExecutionCandidate(
            model_id=mid,
            connection_id=cid,
            connection_version=1,
            provider_code="openai",
            capability_version="v1",
            pricing_version="v1",
            estimated_input_tokens=10,
            maximum_output_tokens=100,
            maximum_cost_micro_usd=100,
            quality_score=0.9,
            cost_score=0.8,
            latency_score=0.9,
            reliability_score=1.0,
            capability_score=0.9,
            penalty=0.0,
            final_score=score,
            meets_quality_floor=floor,
            selection_reason="test",
        )

    cands = [
        _cand("model-a", c1_id, 0.90, floor=True),
        _cand("model-b", c2_id, 0.85, floor=True),
        _cand("model-bad", c3_id, 0.99, floor=False),
    ]

    # Disabled by default -> always picks ranked[0]
    static_bandit = ContextualBanditRouter(exploration_rate=0.0)
    assert static_bandit.select_candidate(task="qa", candidates=cands).model_id == "model-a"

    # With exploration enabled, never picks meets_quality_floor=False, explores unpulled model-b
    bandit = ContextualBanditRouter(exploration_rate=0.8, max_exploration_bonus=0.2)
    bandit.record_outcome(
        task="qa", model_id="model-a", connection_id=c1_id, success=False, latency_ms=20.0
    )
    picked = bandit.select_candidate(task="qa", candidates=cands)
    assert picked.model_id == "model-b"
    assert picked.meets_quality_floor is True


def test_inference_service_semantic_cache_hit_skips_second_upstream_call(tmp_path: Path) -> None:
    dao = SqliteDAO(Database(str(tmp_path / "p6.db")))
    settings = Settings(
        encryption_key="test-secret",
        key_hash_pepper="test-pepper",
        semantic_cache_enabled=True,
        semantic_cache_threshold=0.82,
    )
    cipher = CredentialCipher(settings.encryption_key)
    conn_svc = ConnectionService(dao=dao, cipher=cipher, settings=settings)
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="test-pepper")
    inf_svc = InferenceService(
        dao=dao,
        connection_service=conn_svc,
        settings=settings,
        cache=TTLCache(default_ttl_seconds=60.0),
        circuit_breaker=ProviderCircuitBreaker(),
    )

    now = datetime.now(UTC)
    cid = uuid4()
    dao.add_connection(
        ConnectionRecord(
            id=cid,
            tenant_id="default",
            provider_code="openai",
            connection_name="P6OpenAI",
            base_url="https://api.openai.com/v1",
            encrypted_api_key=cipher.encrypt("sk-test"),
            masked_api_key="sk-...test",
            additional_config={},
            connection_status="connected",
            last_verified_at=now,
            created_at=now,
            updated_at=now,
        )
    )
    dao.upsert_models(
        dao.get_connection(cid, tenant_id="default"),  # type: ignore[arg-type]
        [DiscoveredModel(model_id="gpt-4o-mini", display_name="GPT-4o Mini")],
    )
    dao.update_model_access_status(
        cid, "gpt-4o-mini", "VERIFIED", latency_ms=10, tenant_id="default"
    )
    dao.upsert_capability_verification(
        CapabilityVerificationRecord(
            id=uuid4(),
            connection_id=cid,
            connection_version=1,
            model_id="gpt-4o-mini",
            capability="chat",
            status="VERIFIED",
            verified_at=now,
            expires_at=now + timedelta(hours=1),
            latency_ms=10,
        )
    )

    upstream_calls = 0

    class _Adapter:
        async def chat_completion(self, *, model, messages, temperature=0.7, max_tokens=None):  # type: ignore[no-untyped-def]
            nonlocal upstream_calls
            upstream_calls += 1
            return ChatCompletionResult(
                id="cmpl-p6",
                model=model,
                content="semantic ok",
                finish_reason="stop",
                prompt_tokens=6,
                completion_tokens=2,
                total_tokens=8,
            )

    conn_svc.get_adapter_for_record = lambda rec: _Adapter()  # type: ignore[method-assign, return-value]

    created = gov.create_key(
        VirtualKeyCreateRequest(name="p6-key", max_cost_usd=10.0, max_tokens_budget=1000)
    )

    async def _call(text: str) -> tuple[Response, str]:
        resp = Response()
        res = await create_chat_completion(
            payload=ChatCompletionRequest(
                model="gpt-4o-mini",
                messages=[ChatMessage(role="user", content=text)],
                max_tokens=16,
                temperature=0.0,
                use_cache=True,
            ),
            response=resp,
            service=inf_svc,
            governance=gov,
            concurrency=ConcurrencyLimiter(global_limit=5),
            fair_scheduler=WeightedDeficitScheduler(max_concurrent=5, max_queue_per_tenant=5),
            workload_guard=WorkloadIsolationGuard({"chat": 5}),
            obs=ObservabilityManager(settings),
            authorization=f"Bearer {created.api_key}",
            x_user_id=None,
        )
        return resp, res.choices[0].message.content

    r1, c1 = asyncio.run(_call("Explain why Redis connection pools time out under high load"))
    r2, c2 = asyncio.run(_call("Explain why Redis connection pools time out under high load?"))
    assert r1.headers["X-Cache"] == "MISS"
    assert r2.headers["X-Cache"] == "HIT"
    assert c1 == "semantic ok" and c2 == "semantic ok"
    assert upstream_calls == 1
