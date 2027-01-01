"""Phase 4 (P4.2): Provider Resilience, Retry/Fallback Bounds, Circuit Breaker,
and Duplicate-Settlement Prevention."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from llm_playground.api.base import ChatCompletionResult, DiscoveredModel, ProviderError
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
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.response_cache import TTLCache
from llm_playground.helpers.security import CredentialCipher
from llm_playground.schemas.completions import ChatCompletionRequest
from llm_playground.schemas.keys import VirtualKeyCreateRequest
from llm_playground.services.connection_service import ConnectionService
from llm_playground.services.governance_service import GovernanceService
from llm_playground.services.inference_service import InferenceService


def _setup_resilience_env(tmp_path: Path):
    dao = SqliteDAO(Database(str(tmp_path / f"p42_res_{uuid4().hex[:6]}.db")))
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="p42-pepper")
    cipher = CredentialCipher("p42-enc")
    settings = Settings(
        require_virtual_key=True,
        management_api_key="mgmt",
        encryption_key="p42-enc",
        key_hash_pepper="p42-pepper",
    )
    conn_svc = ConnectionService(dao=dao, settings=settings, cipher=cipher)
    cb = ProviderCircuitBreaker(failure_threshold=2, recovery_seconds=30.0)
    inf = InferenceService(
        dao=dao,
        connection_service=conn_svc,
        settings=settings,
        cache=TTLCache(),
        circuit_breaker=cb,
    )
    now = datetime.now(UTC)
    dao.create_tenant(TenantRecord(id="t1", name="t1", is_active=True, created_at=now))
    dao.create_project(
        ProjectRecord(id="p1", tenant_id="t1", name="p1", is_active=True, created_at=now)
    )
    c1, c2 = uuid4(), uuid4()
    for cid, pcode, model_id in (
        (c1, "openai", "gpt-4o-mini"),
        (c2, "anthropic", "claude-3-5-haiku-latest"),
    ):
        conn = ConnectionRecord(
            id=cid,
            tenant_id="t1",
            provider_code=pcode,
            connection_name=f"Conn-{pcode}",
            base_url="https://api.example.com/v1",
            encrypted_api_key=cipher.encrypt("sk-p42"),
            masked_api_key="sk-...p42",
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
        dao.update_model_access_status(cid, model_id, "VERIFIED", latency_ms=20, tenant_id="t1")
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
    return dao, gov, inf, cb


@pytest.mark.parametrize("status_code", [429, 500, 502, 503, 504])
def test_p42_provider_transient_errors_and_no_double_settlement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status_code: int
) -> None:
    dao, gov, inf, _ = _setup_resilience_env(tmp_path)
    key = gov.create_key(
        VirtualKeyCreateRequest(
            name=f"res-{status_code}",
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
        requested_model="gpt-4o-mini",
        messages=[{"role": "user", "content": "Hello"}],
    )
    req = ChatCompletionRequest(
        model="gpt-4o-mini",
        messages=[{"role": "user", "content": "Hello"}],
        temperature=0.0,
        max_tokens=16,
    )

    class _FailAdapter:
        async def chat_completion(self, **kwargs: object) -> ChatCompletionResult:
            raise ProviderError(
                f"upstream {status_code}",
                code="UPSTREAM_UNAVAILABLE",
                status_code=status_code,
            )

        aclose = AsyncMock()

    monkeypatch.setattr(inf, "_adapter_for_decision", lambda d, tenant_id: _FailAdapter())
    res_id, r_micro, r_tok = gov.authorize_resolved_request(
        record=rec,
        resolved_model="gpt-4o-mini",
        user_id="u1",
        input_tokens=5,
        max_output_tokens=16,
        request_id=f"p42-{status_code}",
    )
    assert res_id is not None

    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            inf.execute_chat_completion(
                req,
                target_model="gpt-4o-mini",
                cache_key=f"p42:{status_code}",
                tenant_id="t1",
                project_id="p1",
                allowed_providers=None,
                messages=[{"role": "user", "content": "Hello"}],
                max_tokens=16,
                decision=decision,
            )
        )
    assert exc.value.status_code == status_code

    gov.release_reservation(key.id, r_micro, reserved_tokens=r_tok, reservation_id=res_id)
    after = dao.get_virtual_key(key.id, tenant_id="t1")
    assert after is not None
    assert after.reserved_cost_micro_usd == 0
    assert after.cost_used_micro_usd == 0


def test_p42_duplicate_settlement_idempotency(tmp_path: Path) -> None:
    dao, gov, _, _ = _setup_resilience_env(tmp_path)
    key = gov.create_key(
        VirtualKeyCreateRequest(
            name="dup-settle",
            tenant_id="t1",
            project_id="p1",
            max_cost_usd=1.0,
        )
    )
    rec = dao.get_virtual_key(key.id, tenant_id="t1")
    assert rec is not None

    res_id, r_micro, r_tok = gov.authorize_resolved_request(
        record=rec,
        resolved_model="gpt-4o-mini",
        user_id="u1",
        input_tokens=10,
        max_output_tokens=10,
        request_id="dup-settle-1",
    )
    assert res_id is not None
    for _ in range(2):
        gov.settle_usage(
            record=rec,
            user_id="u1",
            model="gpt-4o-mini",
            provider_code="openai",
            prompt_tokens=10,
            completion_tokens=10,
            total_tokens=20,
            reserved_micro_usd=r_micro,
            reserved_tokens=r_tok,
            reservation_id=res_id,
        )
    after = dao.get_virtual_key(key.id, tenant_id="t1")
    assert after is not None
    assert after.tokens_used == 20
    assert after.reserved_cost_micro_usd == 0
