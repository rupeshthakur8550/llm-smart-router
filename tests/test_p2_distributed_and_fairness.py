import asyncio
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import redis
from fastapi import HTTPException
from sqlalchemy import create_engine, text

from llm_playground.dao.base import (
    AuditEventRecord,
    ConnectionRecord,
    ProjectRecord,
    TenantRecord,
)
from llm_playground.dao.postgres_dao import PostgresDAO
from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database
from llm_playground.db.migrate import migrate_sqlite_to_postgres
from llm_playground.db.postgres import EXPECTED_POSTGRES_SCHEMA_REVISION, PostgresDatabase
from llm_playground.helpers.fair_scheduler import (
    WeightedDeficitScheduler,
    WorkloadIsolationGuard,
)
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.redis_state import (
    HierarchicalRedisRateLimiter,
    RedisCircuitBreaker,
    RedisTTLCache,
)
from llm_playground.routers.completions import _run_db, _run_db_shielded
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


def _get_live_redis() -> redis.Redis | None:  # type: ignore[type-arg]
    url = os.environ.get("TEST_REDIS_URL") or "redis://127.0.0.1:6379/15"
    try:
        client = redis.Redis.from_url(url, socket_connect_timeout=1.0, socket_timeout=1.0)
        if client.ping():
            return client
    except Exception:
        return None
    return None


def test_event_loop_responsiveness_during_slow_postgres_query() -> None:
    pg_url = _get_live_pg_url()
    if pg_url is None:
        pytest.skip("Live PostgreSQL not available")

    pg = PostgresDatabase(pg_url)
    try:

        def _slow_query() -> int:
            with pg.engine.connect() as conn:
                conn.execute(text("SELECT pg_sleep(0.25)"))
            return 1

        async def _run() -> float:
            max_lag = 0.0
            slow_task = asyncio.create_task(_run_db(_slow_query))
            while not slow_task.done():
                t0 = time.perf_counter()
                await asyncio.sleep(0.01)
                lag = (time.perf_counter() - t0) - 0.01
                max_lag = max(max_lag, lag)
            assert await slow_task == 1
            return max_lag

        max_lag = asyncio.run(_run())
        assert max_lag < 0.10
    finally:
        pg.close()
        _drop_pg_db(pg_url)


def test_cancellation_safe_shielded_cleanup() -> None:
    cleaned = False

    def _cleanup() -> None:
        nonlocal cleaned
        time.sleep(0.05)
        cleaned = True

    async def _run() -> None:
        async def _worker() -> None:
            try:
                await asyncio.sleep(1.0)
            finally:
                await _run_db_shielded(_cleanup)

        task = asyncio.create_task(_worker())
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(_run())
    assert cleaned is True


def test_postgres_schema_revision_validation_and_sqlite_migration(tmp_path: Path) -> None:
    pg_url = _get_live_pg_url()
    if pg_url is None:
        pytest.skip("Live PostgreSQL not available")

    # 1. Seed SQLite source DB with tenant, project, connection, virtual key, and audit event
    sqlite_path = str(tmp_path / "source.db")
    sqlite_db = Database(sqlite_path)
    try:
        sdao = SqliteDAO(sqlite_db)
        now = datetime.now(UTC)
        sdao.create_tenant(TenantRecord(id="t-mig", name="Mig Org", is_active=True, created_at=now))
        sdao.create_project(
            ProjectRecord(
                id="p-mig", tenant_id="t-mig", name="Mig Proj", is_active=True, created_at=now
            )
        )
        sdao.add_connection(
            ConnectionRecord(
                id=uuid4(),
                tenant_id="t-mig",
                provider_code="openai",
                connection_name="Mig Conn",
                base_url="https://api.openai.com/v1",
                encrypted_api_key="enc_blob",
                masked_api_key="sk-...mig",
                additional_config={"env": "mig"},
                connection_status="connected",
                last_verified_at=now,
                created_at=now,
                updated_at=now,
            )
        )
        sdao.record_audit_event(
            AuditEventRecord(
                id=uuid4(),
                tenant_id="t-mig",
                actor_id="admin",
                action="migration.test",
                resource_type="tenant",
                resource_id="t-mig",
                before_state=None,
                after_state={"ok": True},
                request_id="req-mig",
                created_at=now,
            )
        )
    finally:
        sqlite_db.close()

    try:
        # 2. Migrate into fresh PostgreSQL DB (idempotent on second run)
        counts1 = migrate_sqlite_to_postgres(sqlite_path, pg_url)
        counts2 = migrate_sqlite_to_postgres(sqlite_path, pg_url)
        assert counts1["tenants"] >= 2
        assert counts2 == counts1

        pg = PostgresDatabase(pg_url, auto_create_schema=False)
        try:
            pdao = PostgresDAO(pg)
            assert pdao.get_tenant("t-mig") is not None
            assert pdao.get_project("p-mig", tenant_id="t-mig") is not None
            assert len(pdao.list_connections(tenant_id="t-mig")) == 1

            # Missing alembic_version fails schema check
            ok, rev = pg.verify_schema_revision(EXPECTED_POSTGRES_SCHEMA_REVISION)
            assert ok is False and rev is None

            # Matching alembic_version passes schema check
            with pg.engine.begin() as conn:
                conn.execute(
                    text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
                )
                conn.execute(
                    text("INSERT INTO alembic_version (version_num) VALUES (:v)"),
                    {"v": EXPECTED_POSTGRES_SCHEMA_REVISION},
                )
            ok2, rev2 = pg.verify_schema_revision(EXPECTED_POSTGRES_SCHEMA_REVISION)
            assert ok2 is True and rev2 == EXPECTED_POSTGRES_SCHEMA_REVISION
        finally:
            pg.close()
    finally:
        _drop_pg_db(pg_url)


def test_postgres_expire_stale_reservations_concurrent_lock_order() -> None:
    pg_url = _get_live_pg_url()
    if pg_url is None:
        pytest.skip("Live PostgreSQL not available")

    pg = PostgresDatabase(pg_url)
    try:
        dao = PostgresDAO(pg)
        gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="lock-order")
        created = gov.create_key(
            VirtualKeyCreateRequest(
                name="Lock Order Key", max_cost_usd=10.0, max_tokens_budget=5000
            )
        )
        rec = gov.authenticate_key(created.api_key)
        # Insert an IN_FLIGHT reservation, age its expires_at, then run concurrent reserve + expire
        rid = dao.reserve_budget(
            rec.id, 1000, reserve_tokens=50, user_id="u1", request_id="exp_1", ttl_seconds=60
        )
        assert rid is not None
        assert dao.mark_reservation_in_flight(rid) is True
        with pg.engine.begin() as conn:
            conn.execute(
                text("UPDATE usage_reservations SET expires_at = :past WHERE id = :rid"),
                {"past": datetime.now(UTC) - timedelta(seconds=5), "rid": str(rid)},
            )

        def _reserve(i: int) -> bool:
            return (
                dao.reserve_budget(
                    rec.id, 500, reserve_tokens=20, user_id="u2", request_id=f"conc_{i}"
                )
                is not None
            )

        with ThreadPoolExecutor(max_workers=6) as pool:
            f_exp = pool.submit(dao.expire_stale_reservations)
            f_res = [pool.submit(_reserve, i) for i in range(5)]
            expired = f_exp.result()
            assert all(f.result() for f in f_res)
        assert expired >= 1
    finally:
        pg.close()
        _drop_pg_db(pg_url)


def test_hierarchical_redis_rate_limiter_rollback_and_fail_closed() -> None:
    client = _get_live_redis()
    if client is None:
        pytest.skip("Live Redis not available")

    prefix = f"llmp:test_hrl:{uuid4().hex[:8]}:"
    try:
        hrl = HierarchicalRedisRateLimiter(client, prefix=prefix, fail_closed=True)
        # Scope 1 ("global") allows 5, Scope 2 ("key") allows 1.
        # Request 1 succeeds (consumes 1 from global and 1 from key).
        ok1, _, failed1 = hrl.check_scopes([("global", 5, 1), ("key:k1", 1, 1)])
        assert ok1 is True and failed1 is None

        # Request 2 fails on ("key:k1", 1, 1) and MUST roll back ("global", 5, 1)!
        ok2, retry2, failed2 = hrl.check_scopes([("global", 5, 1), ("key:k1", 1, 1)])
        assert ok2 is False and retry2 >= 1000 and failed2 == "key:k1"

        # Another key ("key:k2") still sees 4 remaining on global (4 more succeed, 5th fails).
        for _ in range(4):
            ok_other, _, _ = hrl.check_scopes([("global", 5, 1), ("key:k2", 10, 1)])
            assert ok_other is True
        ok_exhaust, _, failed_exhaust = hrl.check_scopes([("global", 5, 1), ("key:k2", 10, 1)])
        assert ok_exhaust is False and failed_exhaust == "global"
    finally:
        for k in client.scan_iter(f"{prefix}*"):
            client.delete(k)

    # Fail-closed when Redis is unreachable
    bad_client = redis.Redis.from_url("redis://127.0.0.1:6399/0", socket_connect_timeout=0.1)
    bad_hrl = HierarchicalRedisRateLimiter(bad_client, fail_closed=True)
    with pytest.raises(HTTPException) as exc_info:
        bad_hrl.check_scopes([("global", 5, 1)])
    assert exc_info.value.status_code == 503


def test_redis_circuit_breaker_single_half_open_probe_and_cache_flight_lock() -> None:
    client = _get_live_redis()
    if client is None:
        pytest.skip("Live Redis not available")

    cb_prefix = f"llmp:test_cb:{uuid4().hex[:8]}:"
    cache_prefix = f"llmp:test_cache:{uuid4().hex[:8]}:"
    try:
        cb = RedisCircuitBreaker(
            client,
            failure_threshold=2,
            recovery_seconds=0.1,
            probe_lease_seconds=5.0,
            prefix=cb_prefix,
        )
        cb.record_failure("conn-1")
        cb.record_failure("conn-1")
        assert cb.get_state("conn-1") == "OPEN"
        time.sleep(0.15)

        # Concurrent workers race to probe HALF_OPEN: exactly 1 must win!
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: cb.allow_request("conn-1"), range(8)))
        assert sum(1 for r in results if r) == 1
        assert cb.get_state("conn-1") == "HALF_OPEN"

        cb.record_success("conn-1")
        assert cb.get_state("conn-1") == "CLOSED"

        # Singleflight cache lock
        cache = RedisTTLCache(client, prefix=cache_prefix)
        tok1 = cache.acquire_flight_lock("k1", ttl_seconds=5)
        tok2 = cache.acquire_flight_lock("k1", ttl_seconds=5)
        assert tok1 is not None and tok2 is None
        cache.release_flight_lock("k1", tok1)
        tok3 = cache.acquire_flight_lock("k1", ttl_seconds=5)
        assert tok3 is not None
        cache.release_flight_lock("k1", tok3)
    finally:
        for k in client.scan_iter(f"{cb_prefix}*"):
            client.delete(k)
        for k in client.scan_iter(f"{cache_prefix}*"):
            client.delete(k)


def test_weighted_deficit_scheduler_fairness_and_workload_isolation() -> None:
    async def _run() -> None:
        scheduler = WeightedDeficitScheduler(
            max_concurrent=2,
            max_queue_per_tenant=2,
            max_global_queue=10,
            default_deadline_seconds=1.0,
        )
        admitted_order: list[str] = []

        async def _hold(tid: str, hold: float) -> None:
            async with scheduler.admit(tid):
                admitted_order.append(tid)
                await asyncio.sleep(hold)

        # Saturate capacity with noisy tenant-A, then queue tenant-A and tenant-B
        t1 = asyncio.create_task(_hold("tenant-A", 0.08))
        t2 = asyncio.create_task(_hold("tenant-A", 0.08))
        await asyncio.sleep(0.01)
        t3 = asyncio.create_task(_hold("tenant-A", 0.02))
        t4 = asyncio.create_task(_hold("tenant-B", 0.02))
        await asyncio.gather(t1, t2, t3, t4)
        assert "tenant-B" in admitted_order

        # Workload isolation: saturating "stream" does not block "chat"
        guard = WorkloadIsolationGuard({"stream": 1, "chat": 2})
        async with guard.acquire("stream"):
            with pytest.raises(HTTPException) as exc_info:
                async with guard.acquire("stream"):
                    pass
            assert exc_info.value.status_code == 503
            async with guard.acquire("chat"):
                assert guard.active_count("chat") == 1

    asyncio.run(_run())
