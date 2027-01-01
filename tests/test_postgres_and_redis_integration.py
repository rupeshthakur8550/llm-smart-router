import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import redis
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from llm_playground.api.base import DiscoveredModel
from llm_playground.dao.base import (
    AuditEventRecord,
    CapabilityVerificationRecord,
    ConnectionRecord,
    ProjectRecord,
    RevocationRequestRecord,
    TenantRecord,
    UsageLogRecord,
)
from llm_playground.dao.postgres_dao import PostgresDAO
from llm_playground.db.postgres import PostgresDatabase
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.redis_state import (
    RedisCircuitBreaker,
    RedisConcurrencyLimiter,
    RedisTokenBucketLimiter,
    RedisTTLCache,
)
from llm_playground.schemas.keys import VirtualKeyCreateRequest
from llm_playground.services.governance_service import GovernanceService


def _get_live_pg_url() -> str | None:
    url = os.environ.get("TEST_POSTGRES_URL") or "postgresql+psycopg://localhost:5432/postgres"
    try:
        eng = create_engine(url, connect_args={"connect_timeout": 2})
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
        eng.dispose()
    except Exception:
        return None
    db_name = f"llmp_test_{uuid4().hex[:10]}"
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f"CREATE DATABASE {db_name}"))
    admin.dispose()
    base = url.rsplit("/", 1)[0]
    return f"{base}/{db_name}"


def _drop_pg_db(test_url: str) -> None:
    base, db_name = test_url.rsplit("/", 1)
    admin = create_engine(f"{base}/postgres", isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(
            text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = :db AND pid <> pg_backend_pid()"
            ),
            {"db": db_name},
        )
        conn.execute(text(f"DROP DATABASE IF EXISTS {db_name}"))
    admin.dispose()


def test_live_postgres_dao_concurrency_fk_and_uncertain_settlement() -> None:
    pg_url = _get_live_pg_url()
    if pg_url is None:
        pytest.skip("Live PostgreSQL server not reachable in this environment.")

    db = PostgresDatabase(pg_url)
    try:
        dao = PostgresDAO(db)
        gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="pg-test")
        now = datetime.now(UTC)

        # 1. Composite (tenant_id, project_id) FK blocks cross-tenant key creation
        dao.create_tenant(TenantRecord(id="t-pg", name="PG Org", is_active=True, created_at=now))
        dao.create_project(
            ProjectRecord(
                id="p-pg", tenant_id="t-pg", name="PG Proj", is_active=True, created_at=now
            )
        )
        with pytest.raises(IntegrityError):
            gov.create_key(
                VirtualKeyCreateRequest(
                    name="Cross-Tenant PG", tenant_id="default", project_id="p-pg"
                )
            )

        # 2. Connection, models, capability verification & version invalidation
        conn_id = uuid4()
        conn_rec = ConnectionRecord(
            id=conn_id,
            tenant_id="t-pg",
            provider_code="openai",
            connection_name="PG Conn",
            base_url="https://api.openai.com/v1",
            encrypted_api_key="enc-k",
            masked_api_key="sk-...k",
            additional_config={"region": "us"},
            connection_status="connected",
            last_verified_at=now,
            created_at=now,
            updated_at=now,
        )
        dao.add_connection(conn_rec)
        dao.upsert_models(conn_rec, [DiscoveredModel(model_id="gpt-4o-mini", display_name="mini")])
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
                latency_ms=25,
            )
        )
        caps = dao.list_capability_verifications([conn_id], "chat")
        assert (conn_id, "gpt-4o-mini") in caps
        assert caps[(conn_id, "gpt-4o-mini")].status == "VERIFIED"

        dao.invalidate_connection_models(conn_id, tenant_id="t-pg")
        stale = dao.get_capability_verification(conn_id, "gpt-4o-mini", "chat")
        assert stale is not None and stale.status == "STALE"

        # 3. Concurrent SELECT ... FOR UPDATE budget reservations never overspend
        created = gov.create_key(
            VirtualKeyCreateRequest(
                name="PG Concurrent Key",
                tenant_id="t-pg",
                project_id="p-pg",
                max_cost_usd=0.005,
                max_tokens_budget=250,
            )
        )

        def _attempt(i: int) -> bool:
            return (
                dao.reserve_budget(
                    created.id,
                    1000,
                    reserve_tokens=50,
                    user_id=f"u-{i}",
                    request_id=f"pg_exec_{i}",
                )
                is not None
            )

        with ThreadPoolExecutor(max_workers=12) as pool:
            outcomes = list(pool.map(_attempt, range(16)))
        assert sum(1 for ok in outcomes if ok) == 5

        loaded = dao.get_virtual_key(created.id, tenant_id="t-pg")
        assert loaded is not None
        assert loaded.reserved_cost_micro_usd == 5000
        assert loaded.reserved_tokens == 250

        # 4. IN_FLIGHT CAS + UNCERTAIN conservative settlement
        res_id = dao.reserve_budget(
            created.id,
            1000,
            reserve_tokens=50,
            user_id="u-x",
            request_id="pg_uncertain",
            ttl_seconds=60,
        )
        # Budget exhausted -> None; settle one existing reservation first
        assert res_id is None
        u_key = gov.create_key(
            VirtualKeyCreateRequest(
                name="PG Uncertain Key",
                tenant_id="t-pg",
                project_id="p-pg",
                max_tokens_budget=100,
            )
        )
        r_u = dao.reserve_budget(
            u_key.id, 0, reserve_tokens=40, user_id="alice", request_id="pg_u1"
        )
        assert r_u is not None
        assert dao.mark_reservation_in_flight(r_u) is True
        assert dao.mark_reservation_in_flight(r_u) is False
        assert dao.mark_reservation_uncertain(r_u) is True
        with db.engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE usage_reservations "
                    "SET expires_at = '2000-01-01T00:00:00+00:00' WHERE id = :id"
                ),
                {"id": str(r_u)},
            )
        assert dao.expire_stale_reservations() == 1
        assert dao.expire_stale_reservations() == 0
        u_loaded = dao.get_virtual_key(u_key.id)
        assert u_loaded is not None and u_loaded.tokens_used == 40 and u_loaded.reserved_tokens == 0

        # 5. Atomic settle_usage and commit_revocation_review
        r_s = dao.reserve_budget(u_key.id, 0, reserve_tokens=20, user_id="bob", request_id="pg_s1")
        assert r_s is not None
        dao.settle_usage(
            UsageLogRecord(
                id=uuid4(),
                request_id="pg_s1",
                tenant_id="t-pg",
                project_id="p-pg",
                virtual_key_id=u_key.id,
                user_id="bob",
                model="gpt-4o-mini",
                provider_code="openai",
                prompt_tokens=5,
                completion_tokens=5,
                total_tokens=10,
                reserved_cost_micro_usd=0,
                actual_cost_micro_usd=10,
                price_version="2026-12-v1",
                status="success",
                created_at=now,
            ),
            reservation_id=r_s,
        )
        assert dao.get_user_tokens_used(u_key.id, "bob") == 10

        rev_req = RevocationRequestRecord(
            id=uuid4(),
            virtual_key_id=u_key.id,
            requested_by="dev",
            reason="rotation",
            status="pending",
            reviewed_by=None,
            review_notes=None,
            created_at=now,
            reviewed_at=None,
        )
        dao.create_revocation_request(rev_req)
        rev_req.status = "approved"
        rev_req.reviewed_by = "admin"
        rev_req.reviewed_at = now
        u_loaded.is_active = False
        u_loaded.revoked_at = now
        assert dao.commit_revocation_review(
            rev_req,
            u_loaded,
            AuditEventRecord(
                id=uuid4(),
                tenant_id="t-pg",
                actor_id="admin",
                action="virtual_key.revoked",
                resource_type="virtual_key",
                resource_id=str(u_key.id),
                before_state={"is_active": True},
                after_state={"is_active": False},
                request_id="pg-rev",
                created_at=now,
            ),
            tenant_id="t-pg",
        )
    finally:
        db.close()
        _drop_pg_db(pg_url)


def test_live_redis_concurrency_lease_renewal_and_circuit_breaker() -> None:
    client = redis.Redis.from_url("redis://127.0.0.1:6379/0", decode_responses=False)
    try:
        client.ping()
    except Exception:
        pytest.skip("Live Redis server not reachable in this environment.")

    prefix = f"llmp:test:{uuid4().hex[:8]}:"
    try:
        tb = RedisTokenBucketLimiter(client, prefix=f"{prefix}tb:")
        ok, _ = tb.consume(bucket_key="k1", rpm_limit=2, burst_capacity=2, cost=1)
        assert ok is True

        conc = RedisConcurrencyLimiter(client, global_limit=5, lease_ms=5000, prefix=f"{prefix}c:")

        async def _run() -> None:
            async with conc.acquire(key="k1", key_limit=1):
                with pytest.raises(HTTPException):
                    async with conc.acquire(key="k1", key_limit=1):
                        pass

        asyncio.run(_run())
        assert conc.renew_permit(key="k1", permit_id="nonexistent-expired") is False

        cb = RedisCircuitBreaker(
            client, failure_threshold=2, recovery_seconds=30.0, prefix=f"{prefix}cb:"
        )
        cb.record_failure("t1:c1")
        cb.record_failure("t1:c1")
        assert cb.get_state("t1:c1") == "OPEN"
        cb.record_success("t1:c1")
        assert cb.get_state("t1:c1") == "CLOSED"

        rc = RedisTTLCache(client, default_ttl_seconds=30.0, prefix=f"{prefix}cache:")
        assert rc.get("missing") is None

        # Heartbeat cancels active coroutine if lease ownership is lost externally
        conc_hb = RedisConcurrencyLimiter(
            client, global_limit=5, lease_ms=200, prefix=f"{prefix}hb:"
        )

        async def _run_lease_loss() -> None:
            with pytest.raises(asyncio.CancelledError):
                async with conc_hb.acquire(key="k-hb", key_limit=1):
                    # Delete lease key externally to simulate expiry/eviction
                    client.delete(f"{prefix}hb:global")
                    await asyncio.sleep(0.5)

        asyncio.run(_run_lease_loss())
    finally:
        for k in client.scan_iter(f"{prefix}*"):
            client.delete(k)
        client.close()
