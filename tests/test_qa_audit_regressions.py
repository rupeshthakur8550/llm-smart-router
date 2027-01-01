"""Regression tests for defects found during the P0-P3 Production QA Audit."""

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest
import redis
from fastapi import HTTPException

from llm_playground.dao.base import ProjectRecord, TenantRecord
from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.redis_state import (
    RedisCircuitBreaker,
    RedisConcurrencyLimiter,
    RedisTokenBucketLimiter,
    RedisTTLCache,
)
from llm_playground.schemas.keys import VirtualKeyCreateRequest
from llm_playground.services.governance_service import GovernanceService


class _DeadRedis:
    """Minimal Redis stub whose commands all fail with ConnectionError."""

    def register_script(self, _script: str):  # type: ignore[no-untyped-def]
        def _boom(*args, **kwargs):  # type: ignore[no-untyped-def]
            raise redis.ConnectionError("redis down")

        return _boom

    def get(self, *_args, **_kwargs):  # type: ignore[no-untyped-def]
        raise redis.ConnectionError("redis down")

    def set(self, *_args, **_kwargs):  # type: ignore[no-untyped-def]
        raise redis.ConnectionError("redis down")

    def hget(self, *_args, **_kwargs):  # type: ignore[no-untyped-def]
        raise redis.ConnectionError("redis down")

    def hincrby(self, *_args, **_kwargs):  # type: ignore[no-untyped-def]
        raise redis.ConnectionError("redis down")

    def hset(self, *_args, **_kwargs):  # type: ignore[no-untyped-def]
        raise redis.ConnectionError("redis down")

    def delete(self, *_args, **_kwargs):  # type: ignore[no-untyped-def]
        raise redis.ConnectionError("redis down")


def test_redis_controls_fail_closed_or_degrade_safely_on_redis_outage() -> None:
    dead = _DeadRedis()

    # Rate limiter & concurrency limiter must fail closed with HTTP 503 (never raw 500)
    rl = RedisTokenBucketLimiter(dead)  # type: ignore[arg-type]
    with pytest.raises(HTTPException) as rl_exc:
        rl.consume(bucket_key="k1", rpm_limit=10)
    assert rl_exc.value.status_code == 503

    conc = RedisConcurrencyLimiter(dead)  # type: ignore[arg-type]

    async def _acquire() -> None:
        async with conc.acquire(key="k1"):
            pass

    with pytest.raises(HTTPException) as conc_exc:
        asyncio.run(_acquire())
    assert conc_exc.value.status_code == 503

    # Circuit breaker fails closed (OPEN / denied) and suppresses write errors
    cb = RedisCircuitBreaker(dead)  # type: ignore[arg-type]
    assert cb.get_state("c1") == "OPEN"
    allowed, _ = cb.allow_request_with_generation("c1")
    assert allowed is False
    cb.record_success("c1")
    cb.record_failure("c1")

    # Cache gracefully degrades to miss/no-op without crashing inference
    cache = RedisTTLCache(dead)  # type: ignore[arg-type]
    assert cache.get("k1") is None
    assert cache.acquire_flight_lock("k1") is None
    cache.release_flight_lock("k1", "tok")


def test_deactivated_tenant_or_project_rejected_at_key_authentication(tmp_path: Path) -> None:
    dao = SqliteDAO(Database(str(tmp_path / "ten010.db")))
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="test-pepper")
    now = datetime.now(UTC)

    dao.create_tenant(TenantRecord(id="t-deact", name="Deact Org", is_active=True, created_at=now))
    dao.create_project(
        ProjectRecord(
            id="p-deact",
            tenant_id="t-deact",
            name="Proj",
            is_active=True,
            created_at=now,
        )
    )
    created = gov.create_key(
        VirtualKeyCreateRequest(name="k1", tenant_id="t-deact", project_id="p-deact")
    )
    assert gov.authenticate_key(created.api_key).tenant_id == "t-deact"

    # Deactivate tenant -> authenticate_key must immediately reject (403)
    dao._db.conn.execute("UPDATE tenants SET is_active = 0 WHERE id = ?", ("t-deact",))
    dao._db.conn.commit()
    with pytest.raises(HTTPException) as exc_info:
        gov.authenticate_key(created.api_key)
    assert exc_info.value.status_code == 403
