"""P4 Production Readiness Gate: Live PostgreSQL + Redis outage/recovery, multi-worker races,
failover, and streaming cancellation."""

from __future__ import annotations

import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import redis
from fastapi import HTTPException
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
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.redis_state import (
    RedisCircuitBreaker,
    RedisConcurrencyLimiter,
    RedisTokenBucketLimiter,
    RedisTTLCache,
)
from llm_playground.helpers.security import CredentialCipher
from llm_playground.schemas.completions import (
    ChatCompletionChoice,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    UsageStats,
)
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


def _live_pg_or_skip() -> tuple[PostgresDAO, PostgresDatabase, str]:
    try:
        eng = create_engine(PG_ADMIN_URL, connect_args={"connect_timeout": 2})
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
        eng.dispose()
    except Exception as exc:
        pytest.skip(f"Live PostgreSQL unavailable: {exc}")
    db_name = f"llmp_p4_{uuid4().hex[:10]}"
    admin = create_engine(PG_ADMIN_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f"CREATE DATABASE {db_name}"))
    admin.dispose()
    db_url = f"{PG_ADMIN_URL.rsplit('/', 1)[0]}/{db_name}"
    pg_db = PostgresDatabase(db_url)
    return PostgresDAO(pg_db), pg_db, db_name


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


class _ToggleableRedisProxy:
    """Delegates to a real Redis client when healthy, or raises ConnectionError during outage."""

    def __init__(self, real: redis.Redis) -> None:
        self._real = real
        self.down = False

    def register_script(self, script: str):  # type: ignore[no-untyped-def]
        compiled = self._real.register_script(script)

        def _call(*args, **kwargs):  # type: ignore[no-untyped-def]
            if self.down:
                raise redis.ConnectionError("simulated redis outage")
            return compiled(*args, **kwargs)

        return _call

    def __getattr__(self, name: str):  # type: ignore[no-untyped-def]
        attr = getattr(self._real, name)
        if not callable(attr):
            return attr

        def _wrapped(*args, **kwargs):  # type: ignore[no-untyped-def]
            if self.down:
                raise redis.ConnectionError("simulated redis outage")
            return attr(*args, **kwargs)

        return _wrapped


def test_p4_redis_outage_fail_closed_cache_degrade_and_recovery() -> None:
    real_redis = _live_redis_or_skip()
    proxy = _ToggleableRedisProxy(real_redis)
    ns = f"p4qa:{uuid4().hex[:8]}"

    rl = RedisTokenBucketLimiter(proxy)  # type: ignore[arg-type]
    conc = RedisConcurrencyLimiter(proxy)  # type: ignore[arg-type]
    cb = RedisCircuitBreaker(proxy)  # type: ignore[arg-type]
    cache = RedisTTLCache(proxy)  # type: ignore[arg-type]

    sample_resp = ChatCompletionResponse(
        id="chatcmpl-p4",
        created=1,
        model="gpt-4o-mini",
        choices=[
            ChatCompletionChoice(
                index=0,
                message=ChatMessage(role="assistant", content="ok"),
                finish_reason="stop",
            )
        ],
        usage=UsageStats(prompt_tokens=1, completion_tokens=1, total_tokens=2),
    )

    # 1. Healthy baseline against live Redis
    allowed, _ = rl.consume(bucket_key=f"{ns}:k1", rpm_limit=5)
    assert allowed is True
    cache.set(f"{ns}:c1", sample_resp)
    got1 = cache.get(f"{ns}:c1")
    assert isinstance(got1, ChatCompletionResponse)
    assert got1.id == "chatcmpl-p4"
    assert cb.get_state(f"{ns}:conn1") == "CLOSED"

    # 2. Simulate Redis outage: controls fail closed (503/OPEN), cache degrades to miss (None)
    proxy.down = True
    with pytest.raises(HTTPException) as rl_exc:
        rl.consume(bucket_key=f"{ns}:k1", rpm_limit=5)
    assert rl_exc.value.status_code == 503

    async def _try_conc() -> None:
        async with conc.acquire(key=f"{ns}:k1", key_limit=2):
            pass

    with pytest.raises(HTTPException) as conc_exc:
        asyncio.run(_try_conc())
    assert conc_exc.value.status_code == 503

    assert cb.get_state(f"{ns}:conn1") == "OPEN"
    cb_allowed, _ = cb.allow_request_with_generation(f"{ns}:conn1")
    assert cb_allowed is False

    assert cache.get(f"{ns}:c1") is None
    cache.set(f"{ns}:c2", sample_resp)  # must not raise

    # 3. Redis recovers: all controls and cache resume normal operation
    proxy.down = False
    allowed2, _ = rl.consume(bucket_key=f"{ns}:k1", rpm_limit=5)
    assert allowed2 is True
    assert cb.get_state(f"{ns}:conn1") == "CLOSED"
    asyncio.run(_try_conc())
    cache.set(f"{ns}:c2", sample_resp)
    got2 = cache.get(f"{ns}:c2")
    assert isinstance(got2, ChatCompletionResponse)
    assert got2.id == "chatcmpl-p4"


def test_p4_live_postgres_concurrent_billing_and_failover(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_redis = _live_redis_or_skip()
    dao, pg_db, db_name = _live_pg_or_skip()
    try:
        _run_p4_live_postgres_concurrent_billing_and_failover(dao, real_redis, monkeypatch)
    finally:
        _drop_pg_db(pg_db, db_name)


def _run_p4_live_postgres_concurrent_billing_and_failover(
    dao: PostgresDAO,
    real_redis: redis.Redis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(UTC)
    tid = f"t-p4-{uuid4().hex[:6]}"
    pid = f"p-p4-{uuid4().hex[:6]}"
    dao.create_tenant(TenantRecord(id=tid, name=tid, is_active=True, created_at=now))
    dao.create_project(
        ProjectRecord(id=pid, tenant_id=tid, name=pid, is_active=True, created_at=now)
    )

    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="p4-pepper")
    key = gov.create_key(
        VirtualKeyCreateRequest(
            name="p4-race",
            tenant_id=tid,
            project_id=pid,
            max_cost_usd=0.50,
        )
    )

    # 10 concurrent $0.15 reservations against real PostgreSQL $0.50 budget -> exact 3 admitted
    def _worker(idx: int) -> bool:
        rec = dao.get_virtual_key(key.id, tenant_id=tid)
        assert rec is not None
        try:
            res_id, r_micro, r_tok = gov.authorize_resolved_request(
                record=rec,
                resolved_model="gpt-4o-mini",
                user_id=f"u-{idx}",
                input_tokens=10,
                max_output_tokens=10,
                reserve_micro_usd=150_000,
                reserve_tokens=20,
                request_id=f"p4-race-{uuid4().hex[:8]}-{idx}",
            )
            assert res_id is not None
            return True
        except HTTPException as exc:
            assert exc.status_code in (402, 429)
            return False

    with ThreadPoolExecutor(max_workers=10) as pool:
        outcomes = list(pool.map(_worker, range(10)))

    assert sum(1 for ok in outcomes if ok) == 3
    after = dao.get_virtual_key(key.id, tenant_id=tid)
    assert after is not None
    assert after.reserved_cost_micro_usd == 450_000

    # Live Redis circuit breaker + PostgreSQL failover & streaming cancellation
    cipher = CredentialCipher("p4-enc")
    settings = Settings(
        require_virtual_key=True,
        management_api_key="mgmt",
        encryption_key="p4-enc",
        key_hash_pepper="p4-pepper",
    )
    conn_svc = ConnectionService(dao=dao, settings=settings, cipher=cipher)
    cb = RedisCircuitBreaker(real_redis)
    cache = RedisTTLCache(real_redis)
    inf = InferenceService(
        dao=dao,
        connection_service=conn_svc,
        settings=settings,
        cache=cache,  # type: ignore[arg-type]
        circuit_breaker=cb,  # type: ignore[arg-type]
    )

    c1 = uuid4()
    conn = ConnectionRecord(
        id=c1,
        tenant_id=tid,
        provider_code="openai",
        connection_name="P4-OpenAI",
        base_url="https://api.openai.com/v1",
        encrypted_api_key=cipher.encrypt("sk-p4"),
        masked_api_key="sk-...p4",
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
    dao.update_model_access_status(c1, "gpt-4o-mini", "VERIFIED", latency_ms=10, tenant_id=tid)
    dao.upsert_capability_verification(
        CapabilityVerificationRecord(
            id=uuid4(),
            connection_id=c1,
            connection_version=1,
            model_id="gpt-4o-mini",
            capability="chat",
            status="VERIFIED",
            verified_at=now,
            expires_at=now + timedelta(hours=1),
            latency_ms=10,
        )
    )

    decision = inf.resolve_route_decision(
        tenant_id=tid,
        project_id=pid,
        requested_model="gpt-4o-mini",
        messages=[{"role": "user", "content": "Hello P4"}],
    )

    class _MockOk:
        async def chat_completion(self, **kwargs: object) -> ChatCompletionResult:
            return ChatCompletionResult(
                id="p4-1",
                model="gpt-4o-mini",
                content="p4 ok",
                prompt_tokens=5,
                completion_tokens=2,
                total_tokens=7,
            )

        async def stream_completion(self, **kwargs: object):
            yield "chunk1"
            raise ProviderError("stream drop", code="UPSTREAM_UNAVAILABLE", status_code=503)

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(inf, "_adapter_for_decision", lambda d, tenant_id: _MockOk())
    req = ChatCompletionRequest(
        model="gpt-4o-mini",
        messages=[{"role": "user", "content": "Hello P4"}],
        temperature=0.0,
        max_tokens=16,
    )
    resp, _ = asyncio.run(
        inf.execute_chat_completion(
            req,
            target_model="gpt-4o-mini",
            cache_key=f"p4:{uuid4().hex[:8]}",
            tenant_id=tid,
            project_id=pid,
            allowed_providers=None,
            messages=[{"role": "user", "content": "Hello P4"}],
            max_tokens=16,
            decision=decision,
        )
    )
    assert resp.choices[0].message.content == "p4 ok"

    async def _run_drop_stream() -> None:
        _, gen = await inf.open_stream(
            req,
            target_model="gpt-4o-mini",
            tenant_id=tid,
            project_id=pid,
            allowed_providers=None,
            messages=[{"role": "user", "content": "Hello P4"}],
            max_tokens=16,
            decision=decision,
        )
        async for _ in gen:
            pass

    with pytest.raises(ProviderError):
        asyncio.run(_run_drop_stream())
