import asyncio
import time
from collections.abc import Callable

import pytest
from fastapi import HTTPException

from llm_playground.helpers.redis_state import (
    RedisCircuitBreaker,
    RedisConcurrencyLimiter,
    RedisTokenBucketLimiter,
    RedisTTLCache,
)
from llm_playground.schemas.completions import (
    ChatCompletionChoice,
    ChatCompletionResponse,
    ChatMessage,
    UsageStats,
)


class _FakeScript:
    def __init__(self, handler: Callable[..., object]) -> None:
        self._handler = handler

    def __call__(self, keys: list[str], args: list[object]) -> object:
        return self._handler(keys, args)


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, bytes] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.active_permits: set[str] = set()
        self.buckets: dict[str, float] = {}

    def register_script(self, script: str) -> _FakeScript:
        if "HMGET" in script:

            def _tb(keys: list[str], args: list[object]) -> list[int]:
                k = keys[0]
                cap = float(args[0])  # type: ignore[arg-type]
                cost = float(args[2])  # type: ignore[arg-type]
                rem = self.buckets.get(k, cap)
                if rem >= cost:
                    self.buckets[k] = rem - cost
                    return [1, 0]
                return [0, 5000]

            return _FakeScript(_tb)

        if "ZADD" in script:

            def _acq(keys: list[str], args: list[object]) -> list[int]:
                g_limit = int(args[0])  # type: ignore[arg-type]
                k_limit = int(args[1])  # type: ignore[arg-type]
                permit = str(args[2])
                if len(self.active_permits) >= g_limit:
                    return [0, 503]
                if k_limit > 0 and len(self.active_permits) >= k_limit:
                    return [0, 429]
                self.active_permits.add(permit)
                return [1, 0]

            return _FakeScript(_acq)

        def _rel(keys: list[str], args: list[object]) -> int:
            self.active_permits.discard(str(args[0]))
            return 1

        return _FakeScript(_rel)

    def get(self, key: str) -> bytes | None:
        return self.kv.get(key)

    def set(self, key: str, value: str, ex: int = 60) -> bool:
        self.kv[key] = value.encode("utf-8")
        return True

    def hgetall(self, key: str) -> dict[str, str]:
        return self.hashes.get(key, {})

    def hget(self, key: str, field: str) -> str | None:
        return self.hashes.get(key, {}).get(field)

    def hset(
        self,
        key: str,
        field: str | None = None,
        value: str | None = None,
        mapping: dict[str, str] | None = None,
    ) -> int:
        bucket = self.hashes.setdefault(key, {})
        if mapping:
            bucket.update(mapping)
        elif field is not None and value is not None:
            bucket[field] = value
        return 1

    def hincrby(self, key: str, field: str, amount: int = 1) -> int:
        bucket = self.hashes.setdefault(key, {})
        val = int(bucket.get(field, "0")) + amount
        bucket[field] = str(val)
        return val

    def expire(self, key: str, seconds: int) -> bool:
        return True

    def delete(self, key: str) -> int:
        return 1 if self.hashes.pop(key, None) is not None else 0


def test_redis_token_bucket_circuit_breaker_and_cache() -> None:
    fake = _FakeRedis()
    limiter = RedisTokenBucketLimiter(fake)  # type: ignore[arg-type]

    ok, _ = limiter.consume(bucket_key="k1", rpm_limit=2, burst_capacity=2, cost=2.0)
    assert ok is True
    blocked, retry = limiter.consume(bucket_key="k1", rpm_limit=2, burst_capacity=2, cost=1.0)
    assert blocked is False
    assert retry == 5.0

    cb = RedisCircuitBreaker(fake, failure_threshold=2, recovery_seconds=0.0)  # type: ignore[arg-type]
    assert cb.allow_request("tenant-a:conn-1") is True
    cb.record_failure("tenant-a:conn-1")
    cb.record_failure("tenant-a:conn-1")
    assert cb.get_state("tenant-a:conn-1") == "OPEN"
    # recovery_seconds=0.0 -> transitions to HALF_OPEN, then success resets to CLOSED
    assert cb.allow_request("tenant-a:conn-1") is True
    cb.record_success("tenant-a:conn-1")
    assert cb.get_state("tenant-a:conn-1") == "CLOSED"

    cache = RedisTTLCache(fake, default_ttl_seconds=60.0)  # type: ignore[arg-type]
    resp = ChatCompletionResponse(
        id="chatcmpl-redis",
        model="gpt-4o-mini",
        choices=[
            ChatCompletionChoice(index=0, message=ChatMessage(role="assistant", content="hi"))
        ],
        usage=UsageStats(prompt_tokens=1, completion_tokens=1, total_tokens=2),
    )
    cache.set("k-cache", resp)
    loaded = cache.get("k-cache")
    assert isinstance(loaded, ChatCompletionResponse)
    assert loaded.choices[0].message.content == "hi"


def test_redis_concurrency_permits_enforce_limits_and_release() -> None:
    fake = _FakeRedis()
    conc = RedisConcurrencyLimiter(fake, global_limit=5)  # type: ignore[arg-type]

    async def _run() -> None:
        async with conc.acquire(key="k1", key_limit=1):
            assert len(fake.active_permits) == 1
            with pytest.raises(HTTPException) as exc:
                async with conc.acquire(key="k1", key_limit=1):
                    pass
            assert exc.value.status_code == 429
        assert len(fake.active_permits) == 0

    asyncio.run(_run())


def test_concurrency_acquire_does_not_block_event_loop() -> None:
    """A slow Redis acquire runs off-loop, so other coroutines keep making progress."""

    class _SlowRedis(_FakeRedis):
        def register_script(self, script: str):  # type: ignore[no-untyped-def]
            inner = super().register_script(script)
            slow = "ZADD" in script  # slow only the acquire round-trip, not release

            def _maybe_slow(keys: list[str], args: list[object]) -> object:
                if slow:
                    time.sleep(0.2)  # simulate a slow blocking Redis round-trip
                return inner(keys, args)

            return _FakeScript(_maybe_slow)

    limiter = RedisConcurrencyLimiter(_SlowRedis(), global_limit=10)  # type: ignore[arg-type]

    async def _run() -> float:
        async def _work() -> None:
            await asyncio.sleep(0.2)  # concurrent workload, same duration as the slow acquire

        async def _guarded() -> None:
            async with limiter.acquire(key="k"):
                pass

        started = time.monotonic()
        await asyncio.gather(_guarded(), _work())
        return time.monotonic() - started

    # Concurrent (off-loop acquire): ~0.2s. If acquire blocked the loop, the 0.2s acquire
    # and the 0.2s workload would serialize to ~0.4s.
    assert asyncio.run(_run()) < 0.32
