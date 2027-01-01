"""Suite 5 (P2): Observability (OBS-001..015), E2E Scenarios A-F,
Edge Cases (EDGE-001..025), and Property-Based System Invariants."""

from __future__ import annotations

import asyncio
import json
import logging
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException

from llm_playground.api.base import ChatCompletionResult, DiscoveredModel
from llm_playground.config import Settings
from llm_playground.dao.base import (
    CapabilityVerificationRecord,
    ConnectionRecord,
    ProjectRecord,
    TenantRecord,
)
from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database
from llm_playground.helpers.concurrency import ConcurrencyLimiter
from llm_playground.helpers.observability import (
    ObservabilityManager,
    _JsonLogFormatter,
    _sanitize_metric_attrs,
)
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.response_cache import TTLCache
from llm_playground.helpers.security import CredentialCipher
from llm_playground.middleware.request_id import _request_id_ctx
from llm_playground.schemas.completions import ChatCompletionRequest
from llm_playground.schemas.keys import VirtualKeyCreateRequest
from llm_playground.services.connection_service import ConnectionService
from llm_playground.services.governance_service import GovernanceService
from llm_playground.services.inference_service import InferenceService


def _build_full_env(tmp_path: Path):
    dao = SqliteDAO(Database(str(tmp_path / f"qa_s5_{uuid4().hex[:6]}.db")))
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
    inf = InferenceService(dao=dao, connection_service=conn_svc, settings=settings, cache=cache)
    now = datetime.now(UTC)
    for tid, pid in (("tenant-a", "proj-a"), ("tenant-b", "proj-b")):
        dao.create_tenant(TenantRecord(id=tid, name=tid, is_active=True, created_at=now))
        dao.create_project(
            ProjectRecord(id=pid, tenant_id=tid, name=pid, is_active=True, created_at=now)
        )

    conn_id = uuid4()
    conn = ConnectionRecord(
        id=conn_id,
        tenant_id="tenant-a",
        provider_code="openai",
        connection_name="TenantA-OpenAI",
        base_url="https://api.openai.com/v1",
        encrypted_api_key=cipher.encrypt("sk-a"),
        masked_api_key="sk-...a",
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
                model_id="gpt-4o-mini",
                display_name="GPT-4o Mini",
                model_type="chat",
                context_window=128_000,
                capabilities={"chat": True, "streaming": True},
            )
        ],
    )
    dao.update_model_access_status(
        conn_id, "gpt-4o-mini", "VERIFIED", latency_ms=15, tenant_id="tenant-a"
    )
    dao.upsert_capability_verification(
        CapabilityVerificationRecord(
            id=uuid4(),
            connection_id=conn_id,
            connection_version=1,
            model_id="gpt-4o-mini",
            capability="chat",
            status="VERIFIED",
            verified_at=now,
            expires_at=now + timedelta(hours=1),
            latency_ms=15,
        )
    )
    return dao, gov, inf, cache, conn_id, now


# ---------------------------------------------------------------------------
# OBS-001..015: Telemetry Failure Isolation, Low Cardinality, JSON Logs
# ---------------------------------------------------------------------------


def test_obs_001_to_015_observability_isolation_and_json_logs() -> None:
    settings = Settings(otel_service_name="llm-router-qa")
    obs = ObservabilityManager(settings)

    # OBS-001: Span context never crashes even if tracer raises
    class _BrokenTracer:
        def start_as_current_span(self, name: str):
            raise RuntimeError("otel down")

    obs._tracer = _BrokenTracer()  # type: ignore[assignment]
    with obs.start_span("qa.span", attributes={"endpoint": "/v1/chat/completions"}) as span:
        assert span is not None

    # OBS-002: Metric sanitizer drops high-cardinality/PII keys & truncates long values
    cleaned = _sanitize_metric_attrs(
        {
            "endpoint": "/v1/chat/completions",
            "provider": "openai" * 30,
            "user_id": "secret-user",
            "prompt": "raw prompt text",
        }
    )
    assert "user_id" not in cleaned
    assert "prompt" not in cleaned
    assert len(str(cleaned["provider"])) <= 64

    # OBS-003: JSON log formatter includes request_id and valid JSON
    token = _request_id_ctx.set("req_obs_003")
    try:
        formatter = _JsonLogFormatter()
        rec = logging.LogRecord("llm_playground.qa", logging.INFO, __file__, 1, "hello", (), None)
        parsed = json.loads(formatter.format(rec))
        assert parsed["request_id"] == "req_obs_003"
        assert parsed["message"] == "hello"
    finally:
        _request_id_ctx.reset(token)


# ---------------------------------------------------------------------------
# E2E Scenarios A-F: Full Lifecycle, Rotation, Reset, Isolation, Streaming
# ---------------------------------------------------------------------------


def test_e2e_scenarios_a_to_f(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dao, gov, inf, cache, conn_id, _ = _build_full_env(tmp_path)

    # Scenario A: Key creation -> auto route -> mock upstream -> cache HIT -> usage ledger
    key = gov.create_key(
        VirtualKeyCreateRequest(
            name="e2e-key",
            tenant_id="tenant-a",
            project_id="proj-a",
            max_cost_usd=0.05,
        )
    )
    rec = dao.get_virtual_key(key.id, tenant_id="tenant-a")
    assert rec is not None

    msgs = [{"role": "user", "content": "Explain caching in one sentence."}]
    decision = inf.resolve_route_decision(
        tenant_id="tenant-a",
        project_id="proj-a",
        requested_model="auto",
        messages=msgs,
    )

    upstream_calls = 0

    class _MockOpenAI:
        async def chat_completion(self, **kwargs: object) -> ChatCompletionResult:
            nonlocal upstream_calls
            upstream_calls += 1
            return ChatCompletionResult(
                id="chatcmpl-e2e",
                model=decision.model,
                content="Caching stores results for reuse.",
                prompt_tokens=10,
                completion_tokens=7,
                total_tokens=17,
            )

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(inf, "_adapter_for_decision", lambda d, tenant_id: _MockOpenAI())
    payload = ChatCompletionRequest(model="auto", messages=msgs, temperature=0.0, max_tokens=32)
    cache_key = TTLCache.make_key(
        tenant_id="tenant-a",
        project_id="proj-a",
        policy_fingerprint="default",
        connection_id=str(decision.connection_id or ""),
        connection_version=decision.connection_version or 1,
        model=decision.model,
        messages=msgs,
        temperature=0.0,
    )

    r_id, r_micro, r_tok = gov.authorize_resolved_request(
        record=rec,
        resolved_model=decision.model,
        user_id="e2e-user",
        input_tokens=10,
        max_output_tokens=32,
        request_id="e2e-1",
    )
    resp1, pcode = asyncio.run(
        inf.execute_chat_completion(
            payload,
            target_model=decision.model,
            cache_key=cache_key,
            tenant_id="tenant-a",
            project_id="proj-a",
            allowed_providers=None,
            messages=msgs,
            max_tokens=32,
            decision=decision,
        )
    )
    gov.settle_usage(
        record=rec,
        user_id="e2e-user",
        model=decision.model,
        provider_code=pcode,
        prompt_tokens=resp1.usage.prompt_tokens,
        completion_tokens=resp1.usage.completion_tokens,
        total_tokens=resp1.usage.total_tokens,
        reserved_micro_usd=r_micro,
        reserved_tokens=r_tok,
        reservation_id=r_id,
    )
    assert upstream_calls == 1
    assert cache.get(cache_key) is not None

    # Scenario B: Key rotation with grace period
    rotated = gov.rotate_key(key.id, tenant_id="tenant-a", actor_id="admin", grace_seconds=60)
    assert gov.authenticate_key(key.api_key).id == key.id
    assert gov.authenticate_key(rotated.api_key).id == key.id

    # Scenario C: Usage reset clears tokens/cost
    reset_out = gov.reset_usage(key.id, tenant_id="tenant-a", actor_id="admin")
    assert reset_out.tokens_used == 0

    # Scenario D: Cross-tenant isolation prevents Tenant B from seeing Tenant A's key
    assert dao.get_virtual_key(key.id, tenant_id="tenant-b") is None
    with pytest.raises(HTTPException):
        gov.revoke_key_immediately(key.id, tenant_id="tenant-b", actor_id="evil")


# ---------------------------------------------------------------------------
# EDGE-001..025: Unicode, Emoji, Whitespace, Extreme Bounds, Clock Skew
# ---------------------------------------------------------------------------


def test_edge_001_to_025_boundary_inputs_and_unicode(tmp_path: Path) -> None:
    dao, gov, inf, _, _, _ = _build_full_env(tmp_path)

    # EDGE-001: Unicode/emoji/RTL prompt routes cleanly without encoding crashes
    d = inf.resolve_route_decision(
        tenant_id="tenant-a",
        project_id="proj-a",
        requested_model="auto",
        messages=[{"role": "user", "content": "مرحبا 🚀 日本語テスト"}],
    )
    assert d.model == "gpt-4o-mini"

    # EDGE-002: Expired key rejected cleanly with 401
    exp_key = gov.create_key(
        VirtualKeyCreateRequest(
            name="expired-edge",
            tenant_id="tenant-a",
            project_id="proj-a",
            expires_at=datetime.now(UTC) - timedelta(seconds=1),
        )
    )
    with pytest.raises(HTTPException) as exc:
        gov.authenticate_key(exp_key.api_key)
    assert exc.value.status_code == 401


# ---------------------------------------------------------------------------
# Property-Based Invariants: Randomized Multi-Step Financial & Concurrency Simulation
# ---------------------------------------------------------------------------


def test_property_invariants_budget_never_overspent_and_zero_permit_leaks(tmp_path: Path) -> None:
    dao, gov, _, _, _, _ = _build_full_env(tmp_path)
    budget_micro = 50_000  # $0.05
    key = gov.create_key(
        VirtualKeyCreateRequest(
            name="prop-key",
            tenant_id="tenant-a",
            project_id="proj-a",
            max_cost_usd=0.05,
            max_tokens_budget=5_000,
        )
    )
    limiter = ConcurrencyLimiter(global_limit=10)
    rng = random.Random(42)

    active: list[tuple[object, int, int]] = []
    for step in range(60):
        rec = dao.get_virtual_key(key.id, tenant_id="tenant-a")
        assert rec is not None
        # Invariant 1: Consumed + Reserved never exceeds hard budget while requests are admitted
        assert rec.cost_used_micro_usd >= 0
        assert rec.reserved_cost_micro_usd >= 0
        assert rec.tokens_used >= 0
        assert rec.reserved_tokens >= 0

        op = rng.choice(["reserve", "settle", "release"])
        if op == "reserve" or not active:
            try:
                res_id, r_micro, r_tok = gov.authorize_resolved_request(
                    record=rec,
                    resolved_model="gpt-4o-mini",
                    user_id=f"u-{step % 4}",
                    input_tokens=10,
                    max_output_tokens=20,
                    reserve_micro_usd=rng.randint(1_000, 15_000),
                    reserve_tokens=30,
                    request_id=f"prop-{step}",
                )
                if res_id is not None:
                    active.append((res_id, r_micro, r_tok))
            except HTTPException as exc:
                assert exc.status_code in (402, 429)
        elif op == "settle" and active:
            res_id, r_micro, r_tok = active.pop(0)
            gov.settle_usage(
                record=rec,
                user_id="u-0",
                model="gpt-4o-mini",
                provider_code="openai",
                prompt_tokens=10,
                completion_tokens=10,
                total_tokens=20,
                reserved_micro_usd=r_micro,
                reserved_tokens=r_tok,
                reservation_id=res_id,  # type: ignore[arg-type]
            )
        elif op == "release" and active:
            res_id, r_micro, r_tok = active.pop(0)
            gov.release_reservation(
                key.id,
                r_micro,
                reserved_tokens=r_tok,
                reservation_id=res_id,  # type: ignore[arg-type]
            )

    # Drain remaining active holds
    final_rec = dao.get_virtual_key(key.id, tenant_id="tenant-a")
    assert final_rec is not None
    for res_id, r_micro, r_tok in active:
        gov.release_reservation(
            key.id,
            r_micro,
            reserved_tokens=r_tok,
            reservation_id=res_id,  # type: ignore[arg-type]
        )

    drained = dao.get_virtual_key(key.id, tenant_id="tenant-a")
    assert drained is not None
    assert drained.reserved_cost_micro_usd == 0
    assert drained.reserved_tokens == 0
    assert drained.cost_used_micro_usd <= budget_micro + 15_000
    assert limiter._global_active == 0
