"""P4.3 Distributed Production Infrastructure Validation:
Multi-worker Redis/PostgreSQL coordination, billing reconciliation, policy-rejection non-fallback,
and OpenTelemetry observability."""

from __future__ import annotations

import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import redis
from fastapi import HTTPException
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from sqlalchemy import create_engine, text

from llm_playground.api.base import ChatCompletionResult, DiscoveredModel, ProviderError
from llm_playground.config import Settings
from llm_playground.dao.base import (
    CapabilityVerificationRecord,
    ConnectionRecord,
    ProjectRecord,
    TenantRecord,
)
from llm_playground.dao.postgres_dao import PostgresDAO
from llm_playground.db.postgres import PostgresDatabase
from llm_playground.helpers.observability import ObservabilityManager
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.redis_state import (
    RedisCircuitBreaker,
    RedisConcurrencyLimiter,
    RedisTokenBucketLimiter,
)
from llm_playground.helpers.security import CredentialCipher
from llm_playground.middleware.request_id import _request_id_ctx
from llm_playground.schemas.completions import ChatCompletionRequest
from llm_playground.schemas.keys import VirtualKeyCreateRequest
from llm_playground.services.connection_service import ConnectionService
from llm_playground.services.governance_service import GovernanceService
from llm_playground.services.inference_service import InferenceService

PG_ADMIN_URL = (
    os.getenv("TEST_POSTGRES_URL")
    or os.getenv("DATABASE_URL")
    or "postgresql+psycopg://localhost:5432/postgres"
)
REDIS_URL = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")


def _live_redis_or_skip() -> redis.Redis:
    try:
        r = redis.Redis.from_url(REDIS_URL, decode_responses=False, socket_connect_timeout=1.0)
        r.ping()
        return r
    except Exception as exc:
        pytest.skip(f"Live Redis unavailable: {exc}")


def _live_pg_or_skip() -> tuple[PostgresDatabase, str]:
    try:
        eng = create_engine(PG_ADMIN_URL, connect_args={"connect_timeout": 2})
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
        eng.dispose()
    except Exception as exc:
        pytest.skip(f"Live PostgreSQL unavailable: {exc}")
    db_name = f"llmp_p43_{uuid4().hex[:10]}"
    admin = create_engine(PG_ADMIN_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f"CREATE DATABASE {db_name}"))
    admin.dispose()
    db_url = f"{PG_ADMIN_URL.rsplit('/', 1)[0]}/{db_name}"
    return PostgresDatabase(db_url), db_name


def _drop_pg_db(pg_db: PostgresDatabase, db_name: str) -> None:
    pg_db.close()
    admin = create_engine(PG_ADMIN_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(
            text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = :d AND pid <> pg_backend_pid()"
            ),
            {"d": db_name},
        )
        conn.execute(text(f"DROP DATABASE IF EXISTS {db_name}"))
    admin.dispose()


def test_p43_multi_worker_shared_redis_limits_circuit_and_revocation() -> None:
    r1 = _live_redis_or_skip()
    r2 = _live_redis_or_skip()
    pg_db, db_name = _live_pg_or_skip()
    try:
        dao_w1 = PostgresDAO(pg_db)
        dao_w2 = PostgresDAO(pg_db)
        ns = f"p43:{uuid4().hex[:8]}"

        # 1. Shared Redis token bucket across 2 independent worker instances (RPM=3, burst=3)
        lim_w1 = RedisTokenBucketLimiter(r1)
        lim_w2 = RedisTokenBucketLimiter(r2)
        bkey = f"{ns}:rpm"
        results = [
            lim_w1.consume(bucket_key=bkey, rpm_limit=3, burst_capacity=3)[0],
            lim_w2.consume(bucket_key=bkey, rpm_limit=3, burst_capacity=3)[0],
            lim_w1.consume(bucket_key=bkey, rpm_limit=3, burst_capacity=3)[0],
            lim_w2.consume(bucket_key=bkey, rpm_limit=3, burst_capacity=3)[0],
        ]
        assert results == [True, True, True, False]

        # 2. Shared Redis concurrency limiter across 2 worker instances (limit=2)
        c_w1 = RedisConcurrencyLimiter(r1)
        c_w2 = RedisConcurrencyLimiter(r2)
        ckey = f"{ns}:conc"

        async def _cross_worker_conc() -> None:
            async with c_w1.acquire(key=ckey, key_limit=2), c_w2.acquire(key=ckey, key_limit=2):
                with pytest.raises(HTTPException) as exc:
                    async with c_w1.acquire(key=ckey, key_limit=2):
                        pass
                assert exc.value.status_code == 429

        asyncio.run(_cross_worker_conc())

        # 3. Shared circuit breaker state across workers
        cb_w1 = RedisCircuitBreaker(r1, failure_threshold=2, recovery_seconds=30.0)
        cb_w2 = RedisCircuitBreaker(r2, failure_threshold=2, recovery_seconds=30.0)
        cb_key = f"{ns}:cb"
        cb_w1.record_failure(cb_key)
        cb_w2.record_failure(cb_key)
        assert cb_w1.get_state(cb_key) == "OPEN"
        assert cb_w2.get_state(cb_key) == "OPEN"

        # 4. Virtual-key immediate revocation propagated across independent workers
        now = datetime.now(UTC)
        tid = f"t-p43-{uuid4().hex[:6]}"
        pid = f"p-p43-{uuid4().hex[:6]}"
        dao_w1.create_tenant(TenantRecord(id=tid, name=tid, is_active=True, created_at=now))
        dao_w1.create_project(
            ProjectRecord(id=pid, tenant_id=tid, name=pid, is_active=True, created_at=now)
        )
        gov_w1 = GovernanceService(dao=dao_w1, limiter=TokenBucketLimiter(), key_pepper="p43-p")
        gov_w2 = GovernanceService(dao=dao_w2, limiter=TokenBucketLimiter(), key_pepper="p43-p")
        key = gov_w1.create_key(
            VirtualKeyCreateRequest(name="w1-key", tenant_id=tid, project_id=pid)
        )
        assert gov_w2.authenticate_key(key.api_key).id == key.id
        gov_w1.revoke_key_immediately(key.id, tenant_id=tid, actor_id="admin")
        with pytest.raises(HTTPException) as auth_exc:
            gov_w2.authenticate_key(key.api_key)
        assert auth_exc.value.status_code == 401
    finally:
        _drop_pg_db(pg_db, db_name)


def test_p43_postgres_billing_reconciliation_and_policy_non_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_redis = _live_redis_or_skip()
    pg_db, db_name = _live_pg_or_skip()
    try:
        dao = PostgresDAO(pg_db)
        now = datetime.now(UTC)
        tid = f"t-bill-{uuid4().hex[:6]}"
        pid = f"p-bill-{uuid4().hex[:6]}"
        dao.create_tenant(TenantRecord(id=tid, name=tid, is_active=True, created_at=now))
        dao.create_project(
            ProjectRecord(id=pid, tenant_id=tid, name=pid, is_active=True, created_at=now)
        )
        gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="p43-p")
        key = gov.create_key(
            VirtualKeyCreateRequest(
                name="bill-p43",
                tenant_id=tid,
                project_id=pid,
                max_cost_usd=0.60,
            )
        )
        rec = dao.get_virtual_key(key.id, tenant_id=tid)
        assert rec is not None

        # 1. Partial-failure / crash -> UNCERTAIN -> expire -> late reconciliation -> RECONCILED
        res_id, r_micro, r_tok = gov.authorize_resolved_request(
            record=rec,
            resolved_model="gpt-4o-mini",
            user_id="u1",
            input_tokens=20,
            max_output_tokens=100,
            reserve_micro_usd=50_000,
            reserve_tokens=120,
            request_id=f"p43-unc-{uuid4().hex[:6]}",
        )
        assert res_id is not None
        assert gov.mark_reservation_in_flight(res_id) is True
        assert gov.mark_reservation_uncertain(res_id) is True
        with pg_db.engine.begin() as conn:
            conn.execute(
                text("UPDATE usage_reservations SET expires_at = :exp WHERE id = :rid"),
                {"exp": now - timedelta(hours=1), "rid": str(res_id)},
            )
        assert dao.expire_stale_reservations() >= 1
        recon_id = uuid4()
        assert (
            gov.reconcile_verified_usage(
                res_id,
                reconciliation_id=recon_id,
                model="gpt-4o-mini",
                provider_code="openai",
                actual_tokens=45,
                actual_cost_micro_usd=12_000,
            )
            is True
        )
        # Duplicate reconciliation is idempotent
        assert (
            gov.reconcile_verified_usage(
                res_id,
                reconciliation_id=recon_id,
                model="gpt-4o-mini",
                provider_code="openai",
                actual_tokens=45,
                actual_cost_micro_usd=12_000,
            )
            is False
        )
        after = dao.get_virtual_key(key.id, tenant_id=tid)
        assert after is not None
        assert after.reserved_cost_micro_usd == 0
        assert after.tokens_used == 45
        assert after.cost_used_micro_usd == 12_000

        # 2. Policy rejection (400/403) never fails over to another provider
        cipher = CredentialCipher("p43-enc")
        settings = Settings(
            require_virtual_key=True,
            management_api_key="mgmt",
            encryption_key="p43-enc",
            key_hash_pepper="p43-p",
        )
        conn_svc = ConnectionService(dao=dao, settings=settings, cipher=cipher)
        cb = RedisCircuitBreaker(real_redis)
        inf = InferenceService(
            dao=dao,
            connection_service=conn_svc,
            settings=settings,
            circuit_breaker=cb,  # type: ignore[arg-type]
        )
        for pcode, model_id in (
            ("openai", "gpt-4o-mini"),
            ("anthropic", "claude-3-5-haiku-latest"),
        ):
            cid = uuid4()
            conn = ConnectionRecord(
                id=cid,
                tenant_id=tid,
                provider_code=pcode,
                connection_name=f"P43-{pcode}",
                base_url="https://api.example.com/v1",
                encrypted_api_key=cipher.encrypt("sk-p43"),
                masked_api_key="sk-...p43",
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
                        capabilities={"chat": True},
                    )
                ],
            )
            dao.update_model_access_status(cid, model_id, "VERIFIED", latency_ms=20, tenant_id=tid)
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

        decision = inf.resolve_route_decision(
            tenant_id=tid,
            project_id=pid,
            requested_model="auto",
            messages=[{"role": "user", "content": "Hi"}],
        )
        dispatch_count = 0

        class _PolicyRejectAdapter:
            async def chat_completion(self, **kwargs: object) -> ChatCompletionResult:
                nonlocal dispatch_count
                dispatch_count += 1
                raise ProviderError("policy rejected", code="BAD_REQUEST", status_code=400)

            async def aclose(self) -> None:
                return None

        monkeypatch.setattr(
            inf, "_adapter_for_decision", lambda d, tenant_id: _PolicyRejectAdapter()
        )
        req = ChatCompletionRequest(
            model="auto",
            messages=[{"role": "user", "content": "Hi"}],
            temperature=0.0,
            max_tokens=8,
        )
        with pytest.raises(HTTPException) as rej:
            asyncio.run(
                inf.execute_chat_completion(
                    req,
                    target_model=decision.model,
                    cache_key=f"p43:{uuid4().hex[:6]}",
                    tenant_id=tid,
                    project_id=pid,
                    allowed_providers=None,
                    messages=[{"role": "user", "content": "Hi"}],
                    max_tokens=8,
                    decision=decision,
                )
            )
        assert rej.value.status_code == 400
        assert dispatch_count == 1

        # 3. Concurrent budget race on live PostgreSQL
        race_key = gov.create_key(
            VirtualKeyCreateRequest(
                name="p43-concurrent",
                tenant_id=tid,
                project_id=pid,
                max_cost_usd=0.50,
            )
        )

        def _race(idx: int) -> bool:
            r = dao.get_virtual_key(race_key.id, tenant_id=tid)
            assert r is not None
            try:
                gov.authorize_resolved_request(
                    record=r,
                    resolved_model="gpt-4o-mini",
                    user_id=f"u-{idx}",
                    input_tokens=10,
                    max_output_tokens=10,
                    reserve_micro_usd=150_000,
                    reserve_tokens=20,
                    request_id=f"p43-race-{uuid4().hex[:6]}-{idx}",
                )
                return True
            except HTTPException as exc:
                assert exc.status_code in (402, 429)
                return False

        with ThreadPoolExecutor(max_workers=8) as pool:
            admitted = sum(1 for ok in pool.map(_race, range(8)) if ok)
        assert admitted == 3
    finally:
        _drop_pg_db(pg_db, db_name)


def test_p43_observability_metrics_and_request_correlation() -> None:
    reader = InMemoryMetricReader()
    obs = ObservabilityManager(Settings(otel_service_name="llm-router-p43"), metric_reader=reader)
    token = _request_id_ctx.set("req_p43_obs")
    try:
        with obs.start_span("p43.request", attributes={"endpoint": "/v1/chat/completions"}):
            obs.record_llm_generation(
                tenant_id="t1",
                project_id="p1",
                user_id="u1",
                model="claude-haiku-5-5",
                routed_task="trivial_chitchat",
                routed_role="general_assistant",
                cache_hit=False,
                prompt_tokens=10,
                completion_tokens=5,
                total_tokens=15,
                latency_ms=42.0,
                status="success",
            )
    finally:
        _request_id_ctx.reset(token)
    data = reader.get_metrics_data()
    assert data is not None
