"""P4.4 Hardening & Recovery: Post-restart uncertain reconciliation, Redis reconnect recovery,
and OpenTelemetry span/metric correlation without secret or PII leakage."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import redis
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy import create_engine, text

from llm_playground.config import Settings
from llm_playground.dao.base import ProjectRecord, TenantRecord
from llm_playground.dao.postgres_dao import PostgresDAO
from llm_playground.db.postgres import PostgresDatabase
from llm_playground.helpers.observability import ObservabilityManager, _sanitize_metric_attrs
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.redis_state import RedisTokenBucketLimiter
from llm_playground.middleware.request_id import _request_id_ctx
from llm_playground.schemas.keys import VirtualKeyCreateRequest
from llm_playground.services.governance_service import GovernanceService

PG_ADMIN_URL = (
    os.getenv("TEST_POSTGRES_URL")
    or os.getenv("DATABASE_URL")
    or "postgresql+psycopg://localhost:5432/postgres"
)
REDIS_URL = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")


def test_p44_post_restart_uncertain_reconciliation_on_live_postgres() -> None:
    try:
        eng = create_engine(PG_ADMIN_URL, connect_args={"connect_timeout": 2})
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
        eng.dispose()
    except Exception as exc:
        pytest.skip(f"Live PostgreSQL unavailable: {exc}")

    db_name = f"llmp_p44_{uuid4().hex[:10]}"
    admin = create_engine(PG_ADMIN_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f"CREATE DATABASE {db_name}"))
    admin.dispose()
    db_url = f"{PG_ADMIN_URL.rsplit('/', 1)[0]}/{db_name}"

    pg1 = PostgresDatabase(db_url)
    try:
        dao1 = PostgresDAO(pg1)
        now = datetime.now(UTC)
        dao1.create_tenant(TenantRecord(id="t-rec", name="t-rec", is_active=True, created_at=now))
        dao1.create_project(
            ProjectRecord(
                id="p-rec", tenant_id="t-rec", name="p-rec", is_active=True, created_at=now
            )
        )
        gov1 = GovernanceService(dao=dao1, limiter=TokenBucketLimiter(), key_pepper="p44-p")
        key = gov1.create_key(
            VirtualKeyCreateRequest(
                name="restart-key", tenant_id="t-rec", project_id="p-rec", max_cost_usd=1.0
            )
        )
        rec = dao1.get_virtual_key(key.id, tenant_id="t-rec")
        assert rec is not None
        res_id, _, _ = gov1.authorize_resolved_request(
            record=rec,
            resolved_model="gpt-4o-mini",
            user_id="u1",
            input_tokens=15,
            max_output_tokens=50,
            reserve_micro_usd=25_000,
            reserve_tokens=65,
            request_id=f"p44-restart-{uuid4().hex[:6]}",
        )
        assert res_id is not None
        assert gov1.mark_reservation_in_flight(res_id) is True
        assert gov1.mark_reservation_uncertain(res_id) is True
    finally:
        pg1.close()

    # Simulate fresh application worker startup against the same PostgreSQL database
    pg2 = PostgresDatabase(db_url)
    try:
        dao2 = PostgresDAO(pg2)
        gov2 = GovernanceService(dao=dao2, limiter=TokenBucketLimiter(), key_pepper="p44-p")
        with pg2.engine.begin() as conn:
            conn.execute(
                text("UPDATE usage_reservations SET expires_at = :exp WHERE id = :rid"),
                {"exp": datetime.now(UTC) - timedelta(hours=1), "rid": str(res_id)},
            )
        assert dao2.expire_stale_reservations() >= 1
        assert (
            gov2.reconcile_verified_usage(
                res_id,
                reconciliation_id=uuid4(),
                model="gpt-4o-mini",
                provider_code="openai",
                actual_tokens=30,
                actual_cost_micro_usd=9_000,
            )
            is True
        )
        final_rec = dao2.get_virtual_key(key.id, tenant_id="t-rec")
        assert final_rec is not None
        assert final_rec.reserved_cost_micro_usd == 0
        assert final_rec.tokens_used == 30
        assert final_rec.cost_used_micro_usd == 9_000
    finally:
        pg2.close()
        admin2 = create_engine(PG_ADMIN_URL, isolation_level="AUTOCOMMIT")
        with admin2.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :d AND pid <> pg_backend_pid()"
                ),
                {"d": db_name},
            )
            conn.execute(text(f"DROP DATABASE IF EXISTS {db_name}"))
        admin2.dispose()


def test_p44_redis_reconnect_and_otel_span_pii_safety() -> None:
    try:
        r = redis.Redis.from_url(REDIS_URL, decode_responses=False, socket_connect_timeout=1.0)
        r.ping()
    except Exception as exc:
        pytest.skip(f"Live Redis unavailable: {exc}")

    # Redis reconnect check: closing client pool reconnects cleanly on next command
    limiter = RedisTokenBucketLimiter(r)
    r.connection_pool.disconnect()
    ok, _ = limiter.consume(bucket_key=f"p44:reconn:{uuid4().hex[:6]}", rpm_limit=10)
    assert ok is True

    # OTel span & metric cardinality / secret safety
    span_exp = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(span_exp))
    metric_reader = InMemoryMetricReader()
    obs = ObservabilityManager(
        Settings(otel_service_name="llm-router-p44"), metric_reader=metric_reader
    )
    obs._tracer = provider.get_tracer("llm-router-p44")

    token = _request_id_ctx.set("req_p44_trace")
    try:
        with obs.start_span(
            "gateway.request",
            attributes={"endpoint": "/v1/chat/completions", "provider": "openai"},
        ):
            obs.record_llm_generation(
                tenant_id="t1",
                project_id="p1",
                user_id="u1",
                model="claude-haiku-5-5",
                routed_task="trivial_chitchat",
                routed_role="general_assistant",
                cache_hit=False,
                prompt_tokens=12,
                completion_tokens=8,
                total_tokens=20,
                latency_ms=35.0,
                status="success",
            )
    finally:
        _request_id_ctx.reset(token)

    spans = span_exp.get_finished_spans()
    assert len(spans) == 1
    assert spans[0].attributes is not None
    assert spans[0].attributes.get("endpoint") == "/v1/chat/completions"

    sanitized = _sanitize_metric_attrs(
        {
            "endpoint": "/v1/chat/completions",
            "prompt": "secret user prompt",
            "api_key": "sk-secret",
            "user_id": "pii-user",
        }
    )
    assert sanitized == {"endpoint": "/v1/chat/completions"}
