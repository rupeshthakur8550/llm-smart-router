"""Adversarial end-to-end tests for streaming bounds, tool-call usage, and idle deadlines."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from fastapi.responses import Response

from llm_playground.api.base import DiscoveredModel
from llm_playground.config import Settings
from llm_playground.dao.base import CapabilityVerificationRecord, ConnectionRecord
from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database
from llm_playground.helpers.circuit_breaker import ProviderCircuitBreaker
from llm_playground.helpers.concurrency import ConcurrencyLimiter
from llm_playground.helpers.fair_scheduler import WeightedDeficitScheduler, WorkloadIsolationGuard
from llm_playground.helpers.observability import ObservabilityManager
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.security import CredentialCipher
from llm_playground.routers.completions import create_chat_completion
from llm_playground.schemas.completions import ChatCompletionRequest, ChatMessage
from llm_playground.schemas.keys import VirtualKeyCreateRequest
from llm_playground.services.connection_service import ConnectionService
from llm_playground.services.governance_service import GovernanceService
from llm_playground.services.inference_service import InferenceService


def _setup_stream_env(
    tmp_path: Path,
    *,
    stream_timeout_seconds: float = 10.0,
    stream_idle_timeout_seconds: float = 2.0,
):
    dao = SqliteDAO(Database(str(tmp_path / f"stream_{uuid4().hex[:6]}.db")))
    settings = Settings(
        encryption_key="test-secret",
        key_hash_pepper="test-pepper",
        stream_timeout_seconds=stream_timeout_seconds,
        stream_idle_timeout_seconds=stream_idle_timeout_seconds,
    )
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
            connection_name="StreamOpenAI",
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
    created = gov.create_key(
        VirtualKeyCreateRequest(name="stream-key", max_cost_usd=10.0, max_tokens_budget=10_000)
    )
    return dao, settings, conn_svc, gov, inf_svc, created


def test_stream_rejects_total_decoded_buffer_overflow_and_oversized_event(
    tmp_path: Path,
) -> None:
    dao, settings, conn_svc, gov, inf_svc, created = _setup_stream_env(tmp_path)

    class _HugeTotalAdapter:
        async def stream_completion(self, **kwargs):  # type: ignore[no-untyped-def]
            # 12 chunks of 50 KiB = 600 KiB > MAX_STREAM_BUFFER_BYTES (512 KiB)
            for _ in range(12):
                yield "x" * 50_000

    conn_svc.get_adapter_for_record = lambda rec: _HugeTotalAdapter()  # type: ignore[method-assign]
    conc = ConcurrencyLimiter(global_limit=5)

    async def _run() -> list[str]:
        resp = await create_chat_completion(
            payload=ChatCompletionRequest(
                model="gpt-4o-mini",
                messages=[ChatMessage(role="user", content="stream big")],
                max_tokens=16,
                stream=True,
                use_cache=False,
            ),
            response=Response(),
            service=inf_svc,
            governance=gov,
            concurrency=conc,
            fair_scheduler=WeightedDeficitScheduler(max_concurrent=5, max_queue_per_tenant=5),
            workload_guard=WorkloadIsolationGuard({"stream": 5}),
            obs=ObservabilityManager(settings),
            authorization=f"Bearer {created.api_key}",
            x_user_id=None,
        )
        return [chunk async for chunk in resp.body_iterator]  # type: ignore[union-attr]

    chunks = asyncio.run(_run())
    assert any("BAD_UPSTREAM_RESPONSE" in c for c in chunks)
    key = dao.get_virtual_key(created.id, tenant_id="default")
    assert key is not None and key.reserved_tokens > 0 and key.tokens_used == 0

    # Single event > MAX_SSE_EVENT_BYTES (256 KiB)
    class _HugeEventAdapter:
        async def stream_completion(self, **kwargs):  # type: ignore[no-untyped-def]
            yield "y" * 270_000

    conn_svc.get_adapter_for_record = lambda rec: _HugeEventAdapter()  # type: ignore[method-assign]
    chunks2 = asyncio.run(_run())
    assert any("BAD_UPSTREAM_RESPONSE" in c for c in chunks2)


def test_stream_counts_tool_call_arguments_and_handles_malformed_sse(tmp_path: Path) -> None:
    dao, settings, conn_svc, gov, inf_svc, created = _setup_stream_env(tmp_path)

    class _DummyAdapter:
        pass

    conn_svc.get_adapter_for_record = lambda rec: _DummyAdapter()  # type: ignore[method-assign]

    async def _tool_stream(*args, **kwargs):  # type: ignore[no-untyped-def]
        yield (
            'data: {"choices":[{"index":0,"delta":{"tool_calls":'
            '[{"function":{"arguments":"{\\"city\\":\\"San Francisco\\",'
            '\\"units\\":\\"metric\\"}"}}]}}]}\n\n'
        )
        yield "data: [DONE]\n\n"

    inf_svc.open_stream = lambda *a, **kw: asyncio.sleep(  # type: ignore[method-assign]
        0, result=("openai", _tool_stream())
    )

    async def _run_req() -> list[str]:
        resp = await create_chat_completion(
            payload=ChatCompletionRequest(
                model="gpt-4o-mini",
                messages=[ChatMessage(role="user", content="weather")],
                max_tokens=32,
                stream=True,
                use_cache=False,
            ),
            response=Response(),
            service=inf_svc,
            governance=gov,
            concurrency=ConcurrencyLimiter(global_limit=5),
            fair_scheduler=WeightedDeficitScheduler(max_concurrent=5, max_queue_per_tenant=5),
            workload_guard=WorkloadIsolationGuard({"stream": 5}),
            obs=ObservabilityManager(settings),
            authorization=f"Bearer {created.api_key}",
            x_user_id=None,
        )
        return [chunk async for chunk in resp.body_iterator]  # type: ignore[union-attr]

    chunks = asyncio.run(_run_req())
    assert chunks[-1] == "data: [DONE]\n\n"
    key = dao.get_virtual_key(created.id, tenant_id="default")
    assert key is not None and key.reserved_tokens == 0 and key.tokens_used > 2

    # Malformed SSE JSON -> BAD_UPSTREAM_RESPONSE and UNCERTAIN reservation (not 0 tokens)
    async def _bad_sse(*args, **kwargs):  # type: ignore[no-untyped-def]
        yield "data: {broken-json\n\n"

    inf_svc.open_stream = lambda *a, **kw: asyncio.sleep(  # type: ignore[method-assign]
        0, result=("openai", _bad_sse())
    )
    bad_chunks = asyncio.run(_run_req())
    assert any("BAD_UPSTREAM_RESPONSE" in c for c in bad_chunks)
    key_after = dao.get_virtual_key(created.id, tenant_id="default")
    assert key_after is not None and key_after.reserved_tokens > 0


def test_stream_slow_client_backpressure_and_idle_deadline(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    dao, settings, conn_svc, gov, inf_svc, created = _setup_stream_env(
        tmp_path, stream_timeout_seconds=2.0, stream_idle_timeout_seconds=0.06
    )
    monkeypatch.setattr("llm_playground.routers.completions.get_settings", lambda: settings)

    produced = 0

    class _BackpressureAndStallAdapter:
        async def stream_completion(self, **kwargs):  # type: ignore[no-untyped-def]
            nonlocal produced
            produced += 1
            yield "first"
            produced += 1
            yield "second"
            await asyncio.sleep(0.5)  # Exceeds stream_idle_timeout_seconds=0.06
            produced += 1
            yield "never"

    conn_svc.get_adapter_for_record = lambda rec: _BackpressureAndStallAdapter()  # type: ignore[method-assign]

    async def _run() -> list[str]:
        resp = await create_chat_completion(
            payload=ChatCompletionRequest(
                model="gpt-4o-mini",
                messages=[ChatMessage(role="user", content="slow")],
                max_tokens=16,
                stream=True,
                use_cache=False,
            ),
            response=Response(),
            service=inf_svc,
            governance=gov,
            concurrency=ConcurrencyLimiter(global_limit=5),
            fair_scheduler=WeightedDeficitScheduler(max_concurrent=5, max_queue_per_tenant=5),
            workload_guard=WorkloadIsolationGuard({"stream": 5}),
            obs=ObservabilityManager(settings),
            authorization=f"Bearer {created.api_key}",
            x_user_id=None,
        )
        out: list[str] = []
        it = resp.body_iterator.__aiter__()  # type: ignore[union-attr]
        out.append(await it.__anext__())
        # Pull-based backpressure: after consuming 1st chunk, 2nd hasn't been pulled yet.
        assert produced == 1
        async for rest in it:
            out.append(rest)
        return out

    chunks = asyncio.run(_run())
    assert any("STREAM_TIMEOUT" in c for c in chunks)
    assert produced == 2
    key = dao.get_virtual_key(created.id, tenant_id="default")
    assert key is not None and key.reserved_tokens > 0
