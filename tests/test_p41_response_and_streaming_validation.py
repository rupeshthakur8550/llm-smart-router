"""Phase 4 (P4.1): Response & Streaming Validation (empty content, finish_reason,
provider errors, streaming disconnects, cancellation, and partial output)."""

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
    validate_chat_result,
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
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.response_cache import TTLCache
from llm_playground.helpers.security import CredentialCipher
from llm_playground.schemas.completions import (
    ChatCompletionChoice,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatResponseMessage,
)
from llm_playground.schemas.keys import VirtualKeyCreateRequest
from llm_playground.services.connection_service import ConnectionService
from llm_playground.services.governance_service import GovernanceService
from llm_playground.services.inference_service import InferenceService


def _setup_p41_env(tmp_path: Path):
    dao = SqliteDAO(Database(str(tmp_path / f"p41_{uuid4().hex[:6]}.db")))
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="p41-pepper")
    cipher = CredentialCipher("p41-enc")
    settings = Settings(
        require_virtual_key=True,
        management_api_key="mgmt",
        encryption_key="p41-enc",
        key_hash_pepper="p41-pepper",
    )
    conn_svc = ConnectionService(dao=dao, settings=settings, cipher=cipher)
    cache = TTLCache(default_ttl_seconds=60.0)
    inf = InferenceService(dao=dao, connection_service=conn_svc, settings=settings, cache=cache)
    now = datetime.now(UTC)
    dao.create_tenant(TenantRecord(id="t1", name="t1", is_active=True, created_at=now))
    dao.create_project(
        ProjectRecord(id="p1", tenant_id="t1", name="p1", is_active=True, created_at=now)
    )
    cid = uuid4()
    conn = ConnectionRecord(
        id=cid,
        tenant_id="t1",
        provider_code="openai",
        connection_name="P41-OpenAI",
        base_url="https://api.openai.com/v1",
        encrypted_api_key=cipher.encrypt("sk-p41"),
        masked_api_key="sk-...p41",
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
                model_id="gpt-6-luna",
                display_name="GPT-6 Luna",
                model_type="chat",
                context_window=200_000,
                capabilities={"chat": True, "reasoning": True, "streaming": True},
            )
        ],
    )
    dao.update_model_access_status(cid, "gpt-6-luna", "VERIFIED", latency_ms=20, tenant_id="t1")
    dao.upsert_capability_verification(
        CapabilityVerificationRecord(
            id=uuid4(),
            connection_id=cid,
            connection_version=1,
            model_id="gpt-6-luna",
            capability="chat",
            status="VERIFIED",
            verified_at=now,
            expires_at=now + timedelta(hours=1),
            latency_ms=20,
        )
    )
    return dao, gov, inf, cache


def test_p41_empty_content_reasoning_vs_non_empty_and_provider_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dao, gov, inf, cache = _setup_p41_env(tmp_path)
    decision = inf.resolve_route_decision(
        tenant_id="t1",
        project_id="p1",
        requested_model="gpt-6-luna",
        messages=[{"role": "user", "content": "Solve this"}],
    )
    req = ChatCompletionRequest(
        model="gpt-6-luna",
        messages=[{"role": "user", "content": "Solve this"}],
        temperature=0.0,
        max_tokens=120,
    )

    # 1. Empty content with finish_reason="length" (reasoning exhaustion) is valid and not 500
    class _EmptyReasoningAdapter:
        async def chat_completion(self, **kwargs: object) -> ChatCompletionResult:
            return ChatCompletionResult(
                id="cmpl-empty-len",
                model="gpt-6-luna",
                content="",
                finish_reason="length",
                prompt_tokens=20,
                completion_tokens=120,
                total_tokens=140,
            )

        aclose = AsyncMock()

    monkeypatch.setattr(inf, "_adapter_for_decision", lambda d, tenant_id: _EmptyReasoningAdapter())
    resp, _ = asyncio.run(
        inf.execute_chat_completion(
            req,
            target_model="gpt-6-luna",
            cache_key="p41:empty-len",
            tenant_id="t1",
            project_id="p1",
            allowed_providers=None,
            messages=[{"role": "user", "content": "Solve this"}],
            max_tokens=120,
            decision=decision,
        )
    )
    assert resp.choices[0].message.content == ""
    assert resp.choices[0].finish_reason == "length"
    assert resp.usage.completion_tokens == 120

    # 2. Schema roundtrip for ChatResponseMessage(content="")
    parsed = ChatCompletionResponse.model_validate_json(resp.model_dump_json())
    assert parsed.choices[0].message.content == ""
    assert isinstance(
        ChatCompletionChoice(
            index=0, message=ChatResponseMessage(content=""), finish_reason="stop"
        ),
        ChatCompletionChoice,
    )

    # 3. Non-empty content succeeds and caches
    class _NormalAdapter:
        async def chat_completion(self, **kwargs: object) -> ChatCompletionResult:
            return ChatCompletionResult(
                id="cmpl-ok",
                model="gpt-6-luna",
                content="Final answer: 42",
                finish_reason="stop",
                prompt_tokens=20,
                completion_tokens=10,
                total_tokens=30,
            )

        aclose = AsyncMock()

    monkeypatch.setattr(inf, "_adapter_for_decision", lambda d, tenant_id: _NormalAdapter())
    ok_resp, _ = asyncio.run(
        inf.execute_chat_completion(
            req,
            target_model="gpt-6-luna",
            cache_key="p41:ok",
            tenant_id="t1",
            project_id="p1",
            allowed_providers=None,
            messages=[{"role": "user", "content": "Solve this"}],
            max_tokens=120,
            decision=decision,
        )
    )
    assert ok_resp.choices[0].message.content == "Final answer: 42"
    assert cache.get("p41:ok") is not None

    # 4. Provider error responses map cleanly and never cache
    class _ErrAdapter:
        async def chat_completion(self, **kwargs: object) -> ChatCompletionResult:
            raise ProviderError("rate limited", code="RATE_LIMITED", status_code=429)

        aclose = AsyncMock()

    monkeypatch.setattr(inf, "_adapter_for_decision", lambda d, tenant_id: _ErrAdapter())
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            inf.execute_chat_completion(
                req,
                target_model="gpt-6-luna",
                cache_key="p41:err",
                tenant_id="t1",
                project_id="p1",
                allowed_providers=None,
                messages=[{"role": "user", "content": "Solve this"}],
                max_tokens=120,
                decision=decision,
            )
        )
    assert exc.value.status_code == 429
    assert cache.get("p41:err") is None

    # 5. Negative/invalid usage fails validate_chat_result
    with pytest.raises(ProviderError):
        validate_chat_result(
            ChatCompletionResult(
                id="bad",
                model="gpt-6-luna",
                content="hi",
                prompt_tokens=1,
                completion_tokens=-5,
                total_tokens=-4,
            )
        )


def test_p41_streaming_partial_disconnect_and_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dao, gov, inf, _ = _setup_p41_env(tmp_path)
    key = gov.create_key(
        VirtualKeyCreateRequest(
            name="p41-stream",
            tenant_id="t1",
            project_id="p1",
            max_cost_usd=1.0,
        )
    )
    rec = dao.get_virtual_key(key.id, tenant_id="t1")
    assert rec is not None

    decision = inf.resolve_route_decision(
        tenant_id="t1",
        project_id="p1",
        requested_model="gpt-6-luna",
        messages=[{"role": "user", "content": "Stream"}],
    )
    stream_req = ChatCompletionRequest(
        model="gpt-6-luna",
        messages=[{"role": "user", "content": "Stream"}],
        stream=True,
        temperature=0.0,
        max_tokens=64,
    )

    class _PartialDropStreamAdapter:
        def __init__(self) -> None:
            self.closed = False

        async def stream_completion(self, **kwargs: object):
            yield "partial-1 "
            raise ProviderError("upstream reset", code="UPSTREAM_UNAVAILABLE", status_code=503)

        async def aclose(self) -> None:
            self.closed = True

    adapter = _PartialDropStreamAdapter()
    monkeypatch.setattr(inf, "_adapter_for_decision", lambda d, tenant_id: adapter)

    seen_chunks: list[str] = []

    async def _consume_partial() -> None:
        _, gen = await inf.open_stream(
            stream_req,
            target_model="gpt-6-luna",
            tenant_id="t1",
            project_id="p1",
            allowed_providers=None,
            messages=[{"role": "user", "content": "Stream"}],
            max_tokens=64,
            decision=decision,
        )
        async for chunk in gen:
            seen_chunks.append(chunk)

    with pytest.raises(ProviderError):
        asyncio.run(_consume_partial())
    assert any("partial-1" in c for c in seen_chunks)

    # Verify reservation + uncertain accounting can be settled/released cleanly on disconnect
    res_id, r_micro, r_tok = gov.authorize_resolved_request(
        record=rec,
        resolved_model="gpt-6-luna",
        user_id="u1",
        input_tokens=10,
        max_output_tokens=64,
        reserve_micro_usd=1000,
        reserve_tokens=74,
        request_id="p41-cancel-1",
    )
    assert res_id is not None
    assert gov.mark_reservation_in_flight(res_id) is True
    assert gov.mark_reservation_uncertain(res_id) is True
    with dao._db.lock:
        dao._db.conn.execute(
            "UPDATE usage_reservations SET expires_at = ? WHERE id = ?",
            ((datetime.now(UTC) - timedelta(hours=1)).isoformat(), str(res_id)),
        )
        dao._db.conn.commit()
    assert dao.expire_stale_reservations() >= 1
    after = dao.get_virtual_key(key.id, tenant_id="t1")
    assert after is not None
    assert after.reserved_cost_micro_usd == 0
