import asyncio
import multiprocessing
import os
import time
from uuid import uuid4

import pytest
import redis

from llm_playground.config import get_settings
from llm_playground.helpers.redis_state import (
    HierarchicalRedisRateLimiter,
    RedisCircuitBreaker,
    RedisConcurrencyLimiter,
    RedisTTLCache,
)
from llm_playground.routers.completions import _get_db_limiter


def _get_live_redis_url() -> str | None:
    url = os.environ.get("TEST_REDIS_URL") or "redis://127.0.0.1:6379/15"
    try:
        client = redis.Redis.from_url(url, socket_connect_timeout=1.0, socket_timeout=1.0)
        if client.ping():
            return url
    except Exception:
        return None
    return None


def _mp_worker(
    redis_url: str, prefix: str, barrier: multiprocessing.Barrier, out_q: multiprocessing.Queue
) -> None:  # type: ignore[type-arg]
    client = redis.Redis.from_url(redis_url, socket_connect_timeout=1.0, socket_timeout=1.0)
    limiter = RedisConcurrencyLimiter(client, global_limit=2, lease_ms=5000, prefix=prefix)

    async def _run() -> int:
        admitted = 0

        async def _try_one() -> None:
            nonlocal admitted
            try:
                async with limiter.acquire(key="shared-key", key_limit=5):
                    admitted += 1
                    await asyncio.sleep(0.15)
            except Exception:
                pass

        await asyncio.gather(_try_one(), _try_one())
        return admitted

    barrier.wait(timeout=5)
    out_q.put(asyncio.run(_run()))


def test_cross_process_redis_global_concurrency_limit() -> None:
    redis_url = _get_live_redis_url()
    if redis_url is None:
        pytest.skip("Live Redis not available")

    prefix = f"llmp:test_mp:{uuid4().hex[:8]}:"
    client = redis.Redis.from_url(redis_url)
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    out_q: multiprocessing.Queue[int] = ctx.Queue()
    p1 = ctx.Process(target=_mp_worker, args=(redis_url, prefix, barrier, out_q))
    p2 = ctx.Process(target=_mp_worker, args=(redis_url, prefix, barrier, out_q))
    try:
        p1.start()
        p2.start()
        p1.join(timeout=10)
        p2.join(timeout=10)
        assert p1.exitcode == 0 and p2.exitcode == 0
        total_admitted = out_q.get(timeout=2) + out_q.get(timeout=2)
        # Global limit is 2 across both processes (4 total concurrent attempts).
        assert total_admitted <= 2
        assert total_admitted >= 1
    finally:
        for k in client.scan_iter(f"{prefix}*"):
            client.delete(k)


def test_idempotent_rate_limit_refund() -> None:
    redis_url = _get_live_redis_url()
    if redis_url is None:
        pytest.skip("Live Redis not available")

    client = redis.Redis.from_url(redis_url)
    prefix = f"llmp:test_idemp:{uuid4().hex[:8]}:"
    try:
        hrl = HierarchicalRedisRateLimiter(client, prefix=prefix)
        # Consume 2 of 2 tokens
        ok, _, _ = hrl.check_scopes([("global", 2, 2)], request_id="req-1")
        assert ok is True
        # Duplicate refund with same refund_id must only refund once!
        assert hrl.refund_scope(scope_key="global", limit=2, cost=1, refund_id="ref-1") is True
        assert hrl.refund_scope(scope_key="global", limit=2, cost=1, refund_id="ref-1") is False
        # Only 1 token is available (not 2)
        ok1, _, _ = hrl.check_scopes([("global", 2, 1)], request_id="req-2")
        ok2, _, _ = hrl.check_scopes([("global", 2, 1)], request_id="req-3")
        assert ok1 is True and ok2 is False
    finally:
        for k in client.scan_iter(f"{prefix}*"):
            client.delete(k)


def test_circuit_breaker_stale_probe_generation_ignored_and_flight_ownership() -> None:
    redis_url = _get_live_redis_url()
    if redis_url is None:
        pytest.skip("Live Redis not available")

    client = redis.Redis.from_url(redis_url)
    cb_prefix = f"llmp:test_cbgen:{uuid4().hex[:8]}:"
    cache_prefix = f"llmp:test_flgen:{uuid4().hex[:8]}:"
    try:
        cb = RedisCircuitBreaker(
            client,
            failure_threshold=1,
            recovery_seconds=0.05,
            probe_lease_seconds=0.08,
            prefix=cb_prefix,
        )
        cb.record_failure("conn-gen")
        assert cb.get_state("conn-gen") == "OPEN"
        time.sleep(0.08)

        # Worker 1 acquires probe_gen=1
        allowed1, gen1 = cb.allow_request_with_generation("conn-gen")
        assert allowed1 is True and gen1 == 1

        # Probe 1 expires; Worker 2 acquires probe_gen=2
        time.sleep(0.10)
        allowed2, gen2 = cb.allow_request_with_generation("conn-gen")
        assert allowed2 is True and gen2 == 2

        # Stale Worker 1 finishes and reports success with gen1 -> MUST BE IGNORED
        cb.record_success("conn-gen", probe_gen=gen1)
        assert cb.get_state("conn-gen") == "HALF_OPEN"

        # Current Worker 2 finishes and reports success with gen2 -> closes circuit
        cb.record_success("conn-gen", probe_gen=gen2)
        assert cb.get_state("conn-gen") == "CLOSED"

        # Singleflight lock release with wrong token must not delete owner's lock
        cache = RedisTTLCache(client, prefix=cache_prefix)
        tok = cache.acquire_flight_lock("k-own", ttl_seconds=5)
        assert tok is not None
        cache.release_flight_lock("k-own", "wrong-token")
        assert cache.acquire_flight_lock("k-own", ttl_seconds=5) is None
        cache.release_flight_lock("k-own", tok)
        tok2 = cache.acquire_flight_lock("k-own", ttl_seconds=5)
        assert tok2 is not None
        cache.release_flight_lock("k-own", tok2)
    finally:
        for k in client.scan_iter(f"{cb_prefix}*"):
            client.delete(k)
        for k in client.scan_iter(f"{cache_prefix}*"):
            client.delete(k)


def test_configurable_db_thread_limiter() -> None:
    limiter = _get_db_limiter()
    assert int(limiter.total_tokens) == get_settings().db_thread_pool_limit
