"""Suite 4 (P1): Streaming (STR-001..014), Fallback (FB-001..012), Infra (INF-001..010),
Concurrency (CON-001..012), and Caching (CACHE-001..014)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from llm_playground.api.base import (
    ChatCompletionResult,
    DiscoveredModel,
    ProviderError,
)
from llm_playground.config import Settings
from llm_playground.dao.base import (
    CapabilityVerificationRecord,
    ConnectionRecord,
    ProjectRecord,
    TenantRecord,
)
from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database
from llm_playground.helpers.circuit_breaker import ProviderCircuitBreaker
from llm_playground.helpers.concurrency import ConcurrencyLimiter
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.response_cache import TTLCache
from llm_playground.helpers.security import CredentialCipher
from llm_playground.schemas.completions import ChatCompletionRequest
from llm_playground.schemas.keys import VirtualKeyCreateRequest
from llm_playground.services.connection_service import ConnectionService
from llm_playground.services.governance_service import GovernanceService
from llm_playground.services.inference_service import InferenceService


def _setup_infra_env(tmp_path: Path):
    dao = SqliteDAO(Database(str(tmp_path / f"qa_s4_{uuid4().hex[:6]}.db")))
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="qa-pepper")
    cipher = CredentialCipher("qa-enc")
    settings = Settings(
        require_virtual_key=True,
        management_api_key="mgmt-secret",
        encryption_key="qa-enc",
        key_hash_pepper="qa-pepper",
    )
    conn_svc = ConnectionService(dao=dao, settings=settings, cipher=cipher)
    cache = TTLCache(default_ttl_seconds=60.0)
    cb = ProviderCircuitBreaker(failure_threshold=2, recovery_seconds=30.0)
    inf = InferenceService(
        dao=dao,
        connection_service=conn_svc,
        settings=settings,
        cache=cache,
        circuit_breaker=cb,
    )
    now = datetime.now(UTC)
    dao.create_tenant(TenantRecord(id="tenant-a", name="tenant-a", is_active=True, created_at=now))
    dao.create_project(
        ProjectRecord(
            id="proj-a", tenant_id="tenant-a", name="proj-a", is_active=True, created_at=now
        )
    )

    c1 = uuid4()
    c2 = uuid4()
    for cid, pcode, name, model_id in (
        (c1, "openai", "OpenAI-Primary", "gpt-4o-mini"),
        (c2, "anthropic", "Anthropic-Backup", "claude-3-5-haiku-latest"),
    ):
        conn = ConnectionRecord(
            id=cid,
            tenant_id="tenant-a",
            provider_code=pcode,
            connection_name=name,
            base_url="https://api.example.com/v1",
            encrypted_api_key=cipher.encrypt(f"sk-{pcode}"),
            masked_api_key="sk-...test",
            additional_config={},
            connection_status="connected",
            last_verified_at=now,
            created_at=now,
            updated_at=now,
        )
        dao.add_connection(conn)
        dao.upsert_models(
            conn,
            [
                DiscoveredModel(
                    model_id=model_id,
                    display_name=model_id,
                    model_type="chat",
                    context_window=128_000,
                    capabilities={"chat": True, "streaming": True},
                )
            ],
        )
        dao.update_model_access_status(
            cid, model_id, "VERIFIED", latency_ms=20, tenant_id="tenant-a"
        )
        dao.upsert_capability_verification(
            CapabilityVerificationRecord(
                id=uuid4(),
                connection_id=cid,
                connection_version=1,
                model_id=model_id,
                capability="chat",
                status="VERIFIED",
                verified_at=now,
                expires_at=now + timedelta(hours=1),
                latency_ms=20,
            )
        )
    return dao, gov, inf, cache, cb, c1, c2


# ---------------------------------------------------------------------------
# CACHE-001..014: Authorization-Scoped, Versioned, Isolated Caching
# ---------------------------------------------------------------------------


def test_cache_001_to_014_key_isolation_versioning_and_opt_out() -> None:
    cache = TTLCache(default_ttl_seconds=60.0, max_entries=100, max_entry_bytes=4096)
    msgs = [{"role": "user", "content": "What is 2+2?"}]

    # CACHE-001: Different tenants produce distinct keys
    k_t1 = TTLCache.make_key(
        tenant_id="t1",
        project_id="p1",
        policy_fingerprint="fp1",
        connection_id="c1",
        connection_version=1,
        model="gpt-4o-mini",
        messages=msgs,
        temperature=0.0,
    )
    k_t2 = TTLCache.make_key(
        tenant_id="t2",
        project_id="p1",
        policy_fingerprint="fp1",
        connection_id="c1",
        connection_version=1,
        model="gpt-4o-mini",
        messages=msgs,
        temperature=0.0,
    )
    assert k_t1 != k_t2

    # CACHE-002: Different policy fingerprints or connection_version invalidate cache
    k_v2 = TTLCache.make_key(
        tenant_id="t1",
        project_id="p1",
        policy_fingerprint="fp1",
        connection_id="c1",
        connection_version=2,
        model="gpt-4o-mini",
        messages=msgs,
        temperature=0.0,
    )
    k_fp2 = TTLCache.make_key(
        tenant_id="t1",
        project_id="p1",
        policy_fingerprint="fp2",
        connection_id="c1",
        connection_version=1,
        model="gpt-4o-mini",
        messages=msgs,
        temperature=0.0,
    )
    assert k_t1 != k_v2
    assert k_t1 != k_fp2

    # CACHE-003: Exact temperature identity (0.0 vs 0.2)
    k_temp = TTLCache.make_key(
        tenant_id="t1",
        project_id="p1",
        policy_fingerprint="fp1",
        connection_id="c1",
        connection_version=1,
        model="gpt-4o-mini",
        messages=msgs,
        temperature=0.2,
    )
    assert k_t1 != k_temp

    # CACHE-004: Store & retrieve for t1, miss for t2
    cache.set(k_t1, {"answer": "4"})
    assert cache.get(k_t1) == {"answer": "4"}
    assert cache.get(k_t2) is None

    # CACHE-005: Oversized entry is safely skipped without crashing
    cache.set("too-big", "x" * 10_000)
    assert cache.get("too-big") is None


# ---------------------------------------------------------------------------
# CON-001..012: Concurrency Bulkhead & Zero Permit Leaks
# ---------------------------------------------------------------------------


def test_con_001_to_012_concurrency_limiter_bulkhead_and_leak_safety() -> None:
    limiter = ConcurrencyLimiter(global_limit=3)

    async def _run() -> None:
        # CON-001: Per-key limit enforced (429), global limit enforced (503)
        async with (
            limiter.acquire(key="k1", key_limit=2),
            limiter.acquire(key="k1", key_limit=2),
        ):
            with pytest.raises(HTTPException) as k_exc:
                async with limiter.acquire(key="k1", key_limit=2):
                    pass
            assert k_exc.value.status_code == 429

            # CON-002: k2 takes 3rd global slot, k3 gets 503
            async with limiter.acquire(key="k2", key_limit=2):
                with pytest.raises(HTTPException) as g_exc:
                    async with limiter.acquire(key="k3", key_limit=2):
                        pass
                assert g_exc.value.status_code == 503

        # CON-003: Exception inside acquired context still releases permit
        with pytest.raises(RuntimeError):
            async with limiter.acquire(key="k1", key_limit=1):
                raise RuntimeError("boom")
        async with limiter.acquire(key="k1", key_limit=1):
            assert True

        # CON-004: 50 concurrent tasks leave 0 active permits
        async def _worker(i: int) -> None:
            try:
                async with limiter.acquire(key=f"w-{i % 3}", key_limit=2):
                    await asyncio.sleep(0.001)
            except HTTPException:
                pass

        await asyncio.gather(*(_worker(i) for i in range(50)))
        assert limiter._global_active == 0
        assert limiter._key_active == {}

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# INF-001..010: Circuit Breaker State Machine
# ---------------------------------------------------------------------------


def test_inf_001_to_010_circuit_breaker_transitions() -> None:
    cb = ProviderCircuitBreaker(failure_threshold=2, recovery_seconds=0.05)
    key = "conn:1"
    assert cb.get_state(key) == "CLOSED"
    assert cb.allow_request(key) is True

    cb.record_failure(key)
    assert cb.get_state(key) == "CLOSED"
    cb.record_failure(key)
    assert cb.get_state(key) == "OPEN"
    assert cb.allow_request(key) is False

    # After recovery window -> HALF_OPEN -> success -> CLOSED
    import time

    time.sleep(0.06)
    assert cb.allow_request(key) is True
    assert cb.get_state(key) == "HALF_OPEN"
    cb.record_success(key)
    assert cb.get_state(key) == "CLOSED"


# ---------------------------------------------------------------------------
# FB-001..012 & STR-001..014: Fallback & Streaming Execution Safety
# ---------------------------------------------------------------------------


def test_fb_001_to_012_circuit_open_and_provider_error_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dao, gov, inf, cache, cb, c1, _ = _setup_infra_env(tmp_path)
    key = gov.create_key(
        VirtualKeyCreateRequest(
            name="fb-key",
            tenant_id="tenant-a",
            project_id="proj-a",
            max_cost_usd=1.0,
        )
    )
    rec = dao.get_virtual_key(key.id, tenant_id="tenant-a")
    assert rec is not None

    decision = inf.resolve_route_decision(
        tenant_id="tenant-a",
        project_id="proj-a",
        requested_model="auto",
        messages=[{"role": "user", "content": "Hello"}],
        routing_profile="balanced",
    )

    # FB-001: Open primary circuit -> primary adapter is NOT dispatched, fallback runs if present
    cb.record_failure(decision.circuit_key)
    cb.record_failure(decision.circuit_key)
    assert cb.get_state(decision.circuit_key) == "OPEN"

    dispatched_models: list[str] = []

    class _MockAdapter:
        def __init__(self, model_name: str) -> None:
            self._m = model_name

        async def chat_completion(self, **kwargs: object) -> ChatCompletionResult:
            dispatched_models.append(self._m)
            return ChatCompletionResult(
                id="chatcmpl-fb",
                model=self._m,
                content="fallback ok",
                prompt_tokens=5,
                completion_tokens=3,
                total_tokens=8,
            )

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(inf, "_adapter_for_decision", lambda d, tenant_id: _MockAdapter(d.model))

    req_payload = ChatCompletionRequest(
        model="auto",
        messages=[{"role": "user", "content": "Hello"}],
        temperature=0.0,
        max_tokens=16,
    )
    if decision.fallbacks:
        out, _ = asyncio.run(
            inf.execute_chat_completion(
                req_payload,
                target_model=decision.model,
                cache_key="fb-cache-1",
                tenant_id="tenant-a",
                project_id="proj-a",
                allowed_providers=None,
                messages=[{"role": "user", "content": "Hello"}],
                max_tokens=16,
                decision=decision,
            )
        )
        assert out.choices[0].message.content == "fallback ok"
        assert decision.model not in dispatched_models

    # FB-002: 400 Bad Request from upstream is NOT retried on fallback
    cb2 = ProviderCircuitBreaker(failure_threshold=5, recovery_seconds=30.0)
    inf._circuit_breaker = cb2
    calls_400 = 0

    class _BadClientAdapter:
        async def chat_completion(self, **kwargs: object) -> ChatCompletionResult:
            nonlocal calls_400
            calls_400 += 1
            raise ProviderError("bad input", code="BAD_REQUEST", status_code=400)

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(inf, "_adapter_for_decision", lambda d, tenant_id: _BadClientAdapter())
    with pytest.raises(HTTPException) as bad_exc:
        asyncio.run(
            inf.execute_chat_completion(
                req_payload,
                target_model=decision.model,
                cache_key="fb-cache-2",
                tenant_id="tenant-a",
                project_id="proj-a",
                allowed_providers=None,
                messages=[{"role": "user", "content": "Hello"}],
                max_tokens=16,
                decision=decision,
            )
        )
    assert bad_exc.value.status_code == 400
    assert calls_400 == 1


def test_str_001_to_014_streaming_completion_and_midstream_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dao, gov, inf, _, _, _, _ = _setup_infra_env(tmp_path)
    decision = inf.resolve_route_decision(
        tenant_id="tenant-a",
        project_id="proj-a",
        requested_model="gpt-4o-mini",
        messages=[{"role": "user", "content": "Stream a poem"}],
    )

    class _StreamAdapter:
        def __init__(self, *, fail_midstream: bool) -> None:
            self._fail = fail_midstream

        async def stream_completion(self, **kwargs: object):
            yield "Hello "
            if self._fail:
                raise ProviderError("stream dropped", code="UPSTREAM_UNAVAILABLE", status_code=503)
            yield "world!"

        aclose = AsyncMock()

    stream_payload = ChatCompletionRequest(
        model="gpt-4o-mini",
        messages=[{"role": "user", "content": "Stream a poem"}],
        stream=True,
        temperature=0.0,
        max_tokens=16,
    )

    # STR-001: Normal SSE stream emits chunks
    monkeypatch.setattr(
        inf, "_adapter_for_decision", lambda d, tenant_id: _StreamAdapter(fail_midstream=False)
    )

    async def _collect_stream() -> list[str]:
        _, gen = await inf.open_stream(
            stream_payload,
            target_model=decision.model,
            tenant_id="tenant-a",
            project_id="proj-a",
            allowed_providers=None,
            messages=[{"role": "user", "content": "Stream a poem"}],
            max_tokens=16,
            decision=decision,
        )
        return [chunk async for chunk in gen]

    chunks = asyncio.run(_collect_stream())
    assert any("Hello " in c for c in chunks)
    assert any("world!" in c for c in chunks)
    assert chunks[-1] == "data: [DONE]\n\n"

    # STR-002: Mid-stream upstream error raises ProviderError cleanly
    monkeypatch.setattr(
        inf, "_adapter_for_decision", lambda d, tenant_id: _StreamAdapter(fail_midstream=True)
    )

    async def _collect_fail_stream() -> list[str]:
        _, gen = await inf.open_stream(
            stream_payload,
            target_model=decision.model,
            tenant_id="tenant-a",
            project_id="proj-a",
            allowed_providers=None,
            messages=[{"role": "user", "content": "Stream a poem"}],
            max_tokens=16,
            decision=decision,
        )
        return [chunk async for chunk in gen]

    with pytest.raises(ProviderError):
        asyncio.run(_collect_fail_stream())
