"""Tests for P5 Adaptive Intelligence: compression, intelligence_policy, and explainability."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from fastapi.responses import Response

from llm_playground.api.base import ChatCompletionResult, DiscoveredModel
from llm_playground.config import Settings
from llm_playground.dao.base import CapabilityVerificationRecord, ConnectionRecord
from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database
from llm_playground.governance.policy_engine import PolicyScope, resolve_effective_policy
from llm_playground.helpers.circuit_breaker import ProviderCircuitBreaker
from llm_playground.helpers.concurrency import ConcurrencyLimiter
from llm_playground.helpers.fair_scheduler import WeightedDeficitScheduler, WorkloadIsolationGuard
from llm_playground.helpers.observability import ObservabilityManager
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.security import CredentialCipher
from llm_playground.intelligence.query_rewriter import compress_prompt_losslessly
from llm_playground.routers.completions import create_chat_completion
from llm_playground.schemas.completions import ChatCompletionRequest, ChatMessage
from llm_playground.schemas.keys import VirtualKeyCreateRequest
from llm_playground.services.connection_service import ConnectionService
from llm_playground.services.governance_service import GovernanceService
from llm_playground.services.inference_service import InferenceService


def test_lossless_compression_saves_tokens_and_preserves_constraints() -> None:
    verbose = (
        "I would really appreciate it if you could in order to debug `retry_count = 3` "
        "due to the fact that https://status.example.com is failing at this point in time "
        "and do not ever drop errors!!"
    )
    res = compress_prompt_losslessly([{"role": "user", "content": verbose}], enabled=True)
    assert res.applied is True
    assert res.tokens_saved > 0
    assert res.constraints_preserved is True
    assert res.protected_segments_preserved is True
    compressed = res.messages[0]["content"]
    assert "`retry_count = 3`" in compressed
    assert "https://status.example.com" in compressed
    assert "not" in compressed.lower()
    assert len(compressed) < len(verbose)

    # Pure code and verbatim constraints must be skipped cleanly
    code_res = compress_prompt_losslessly(
        [
            {
                "role": "user",
                "content": "```python\ndef fn():\n    in_order_to = 1\n    return in_order_to\n```",
            }
        ],
        enabled=True,
    )
    assert code_res.applied is False
    assert code_res.reason == "skip_code_or_structured"

    exact_res = compress_prompt_losslessly(
        [
            {
                "role": "user",
                "content": "Translate verbatim in order to keep due to the fact that intact.",
            }
        ],
        enabled=True,
    )
    assert exact_res.applied is False
    assert exact_res.reason == "skip_exact_constraint"


def test_intelligence_policy_hierarchy_and_cache_fingerprint() -> None:
    off_pol = resolve_effective_policy(
        key_record=None,
        requested_intelligence_policy="compress",
        platform_policy=PolicyScope(force_intelligence_policy="off"),
    )
    assert off_pol.intelligence_policy == "off"
    assert off_pol.rewrite_enabled is False
    assert off_pol.compression_enabled is False

    comp_pol = resolve_effective_policy(
        key_record=None,
        requested_intelligence_policy="compress",
    )
    std_pol = resolve_effective_policy(
        key_record=None,
        requested_intelligence_policy="standard",
    )
    assert comp_pol.compression_enabled is True
    assert std_pol.compression_enabled is False
    assert comp_pol.fingerprint() != std_pol.fingerprint()


def test_chat_completion_applies_compression_and_emits_explainability_headers(
    tmp_path: Path,
) -> None:
    dao = SqliteDAO(Database(str(tmp_path / "p5.db")))
    settings = Settings(encryption_key="test-secret", key_hash_pepper="test-pepper")
    cipher = CredentialCipher(settings.encryption_key)
    conn_svc = ConnectionService(dao=dao, cipher=cipher, settings=settings)
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="test-pepper")
    inf_svc = InferenceService(
        dao=dao,
        connection_service=conn_svc,
        settings=settings,
        circuit_breaker=ProviderCircuitBreaker(),
    )

    now = datetime.now(UTC)
    cid = uuid4()
    dao.add_connection(
        ConnectionRecord(
            id=cid,
            tenant_id="default",
            provider_code="openai",
            connection_name="P5OpenAI",
            base_url="https://api.openai.com/v1",
            encrypted_api_key=cipher.encrypt("sk-super-secret-value"),
            masked_api_key="sk-...ret",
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

    seen_prompts: list[str] = []

    class _Adapter:
        async def chat_completion(self, *, model, messages, temperature=0.7, max_tokens=None):  # type: ignore[no-untyped-def]
            seen_prompts.append(messages[-1]["content"])
            return ChatCompletionResult(
                id="cmpl-p5",
                model=model,
                content="ok",
                finish_reason="stop",
                prompt_tokens=6,
                completion_tokens=2,
                total_tokens=8,
            )

    conn_svc.get_adapter_for_record = lambda rec: _Adapter()  # type: ignore[method-assign, return-value]

    created = gov.create_key(
        VirtualKeyCreateRequest(name="p5-key", max_cost_usd=10.0, max_tokens_budget=1000)
    )
    resp = Response()
    asyncio.run(
        create_chat_completion(
            payload=ChatCompletionRequest(
                model="auto",
                messages=[
                    ChatMessage(
                        role="user",
                        content=(
                            "I would really appreciate it if you could in order to explain "
                            "why latency spikes due to the fact that queue depth grows "
                            "at this point in time."
                        ),
                    )
                ],
                max_tokens=16,
                intelligence_policy="compress",
                use_cache=False,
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
    )

    assert resp.headers["X-Intelligence-Policy"] == "compress"
    assert resp.headers["X-Prompt-Compressed"] == "true"
    assert int(resp.headers["X-Tokens-Saved-Est"]) > 0
    assert resp.headers["X-Route-Reason"]
    assert "sk-super-secret-value" not in resp.headers["X-Route-Reason"]
    assert "due to the fact that" not in seen_prompts[0]
