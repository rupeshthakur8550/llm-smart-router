import asyncio
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import redis
from fastapi import HTTPException

from llm_playground.schemas.completions import ChatCompletionResponse

# Atomic Redis Lua token bucket: returns {allowed (1|0), retry_after_ms}
_TOKEN_BUCKET_LUA = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local refill_per_ms = tonumber(ARGV[2])
local cost = tonumber(ARGV[3])
local now_ms = tonumber(ARGV[4])
local ttl_ms = tonumber(ARGV[5])

local data = redis.call('HMGET', key, 'tokens', 'last_ms')
local tokens = tonumber(data[1])
local last_ms = tonumber(data[2])

if tokens == nil then
    tokens = capacity
    last_ms = now_ms
else
    local elapsed = math.max(0, now_ms - last_ms)
    tokens = math.min(capacity, tokens + elapsed * refill_per_ms)
    last_ms = now_ms
end

if tokens >= cost then
    tokens = tokens - cost
    redis.call('HSET', key, 'tokens', tostring(tokens), 'last_ms', tostring(last_ms))
    redis.call('PEXPIRE', key, ttl_ms)
    return {1, 0}
end

local deficit = cost - tokens
local retry_ms = math.max(1000, math.ceil(deficit / refill_per_ms))
redis.call('HSET', key, 'tokens', tostring(tokens), 'last_ms', tostring(last_ms))
redis.call('PEXPIRE', key, ttl_ms)
return {0, retry_ms}
"""

# Atomic Redis ZSET lease permits for bulkhead concurrency (auto-expires crashed worker leases).
_ACQUIRE_PERMIT_LUA = """
local global_key = KEYS[1]
local scope_key = KEYS[2]
local global_limit = tonumber(ARGV[1])
local scope_limit = tonumber(ARGV[2])
local permit_id = ARGV[3]
local now_ms = tonumber(ARGV[4])
local lease_ms = tonumber(ARGV[5])
local exp_ms = now_ms + lease_ms

redis.call('ZREMRANGEBYSCORE', global_key, '-inf', now_ms)
redis.call('ZREMRANGEBYSCORE', scope_key, '-inf', now_ms)

if redis.call('ZCARD', global_key) >= global_limit then
    return {0, 503}
end
if scope_limit > 0 and redis.call('ZCARD', scope_key) >= scope_limit then
    return {0, 429}
end

redis.call('ZADD', global_key, exp_ms, permit_id)
redis.call('PEXPIRE', global_key, lease_ms + 5000)
if scope_limit > 0 then
    redis.call('ZADD', scope_key, exp_ms, permit_id)
    redis.call('PEXPIRE', scope_key, lease_ms + 5000)
end
return {1, 0}
"""

_RELEASE_PERMIT_LUA = """
redis.call('ZREM', KEYS[1], ARGV[1])
redis.call('ZREM', KEYS[2], ARGV[1])
return 1
"""


class RedisTokenBucketLimiter:
    """Multi-worker safe Redis Lua Token Bucket rate limiter (RPM & TPM)."""

    def __init__(self, client: redis.Redis, *, prefix: str = "llmp:tb:") -> None:  # type: ignore[type-arg]
        self._client = client
        self._prefix = prefix
        self._script = client.register_script(_TOKEN_BUCKET_LUA)

    def consume(
        self,
        *,
        bucket_key: str,
        rpm_limit: int,
        burst_capacity: int | None = None,
        cost: float = 1.0,
    ) -> tuple[bool, float]:
        if rpm_limit <= 0:
            return False, 60.0

        capacity = float(max(burst_capacity or rpm_limit, 1))
        refill_per_ms = float(rpm_limit) / 60_000.0
        now_ms = int(time.time() * 1000)
        ttl_ms = 120_000

        res = self._script(
            keys=[f"{self._prefix}{bucket_key}"],
            args=[capacity, refill_per_ms, cost, now_ms, ttl_ms],
        )
        allowed = int(res[0]) == 1
        retry_after = float(res[1]) / 1000.0
        return allowed, retry_after


class RedisConcurrencyLimiter:
    """Multi-worker safe distributed bulkhead permits using Redis ZSET leases."""

    def __init__(
        self,
        client: redis.Redis,  # type: ignore[type-arg]
        *,
        global_limit: int = 500,
        lease_ms: int = 130_000,
        prefix: str = "llmp:conc:",
    ) -> None:
        self._client = client
        self._global_limit = global_limit
        self._lease_ms = lease_ms
        self._prefix = prefix
        self._acquire_script = client.register_script(_ACQUIRE_PERMIT_LUA)
        self._release_script = client.register_script(_RELEASE_PERMIT_LUA)

    @asynccontextmanager
    async def acquire(self, *, key: str, key_limit: int | None = None) -> AsyncIterator[None]:
        permit_id = uuid.uuid4().hex
        global_key = f"{self._prefix}global"
        scope_key = f"{self._prefix}key:{key}"
        now_ms = int(time.time() * 1000)

        # Dispatch the blocking Redis round-trips off the event loop so one request's
        # permit I/O does not stall every other coroutine in this worker.
        # ponytail: sync client on a threadpool (ceiling: its thread count). Swap to
        # redis.asyncio if the threadpool itself becomes the bottleneck.
        res = await asyncio.to_thread(
            self._acquire_script,
            keys=[global_key, scope_key],
            args=[self._global_limit, key_limit or 0, permit_id, now_ms, self._lease_ms],
        )
        if int(res[0]) != 1:
            status_code = int(res[1])
            detail = (
                "Gateway concurrency capacity reached."
                if status_code == 503
                else "Too many concurrent requests for this virtual key."
            )
            raise HTTPException(status_code=status_code, detail=detail)

        try:
            yield
        finally:
            await asyncio.to_thread(
                self._release_script, keys=[global_key, scope_key], args=[permit_id]
            )


class RedisCircuitBreaker:
    """Shared multi-worker provider circuit breaker backed by Redis hashes."""

    def __init__(
        self,
        client: redis.Redis,  # type: ignore[type-arg]
        *,
        failure_threshold: int = 5,
        recovery_seconds: float = 30.0,
        prefix: str = "llmp:cb:",
    ) -> None:
        self._client = client
        self._threshold = failure_threshold
        self._recovery_seconds = recovery_seconds
        self._prefix = prefix

    def _rkey(self, key: str) -> str:
        return f"{self._prefix}{key}"

    def allow_request(self, key: str) -> bool:
        data = self._client.hgetall(self._rkey(key))
        if not data:
            return True
        state = data.get("state", b"CLOSED")
        state_str = state.decode("utf-8") if isinstance(state, bytes) else str(state)
        if state_str == "CLOSED":
            return True
        if state_str == "OPEN":
            opened_raw = data.get("opened_at", b"0")
            opened_at = float(
                opened_raw.decode("utf-8") if isinstance(opened_raw, bytes) else opened_raw
            )
            if time.time() - opened_at >= self._recovery_seconds:
                self._client.hset(self._rkey(key), "state", "HALF_OPEN")
                return True
            return False
        return True

    def record_success(self, key: str) -> None:
        self._client.delete(self._rkey(key))

    def record_failure(self, key: str) -> None:
        rkey = self._rkey(key)
        failures = int(self._client.hincrby(rkey, "failures", 1))
        state = self._client.hget(rkey, "state")
        state_str = state.decode("utf-8") if isinstance(state, bytes) else str(state or "")
        if failures >= self._threshold or state_str == "HALF_OPEN":
            self._client.hset(
                rkey,
                mapping={"state": "OPEN", "opened_at": str(time.time())},
            )
        self._client.expire(rkey, int(self._recovery_seconds * 4))

    def get_state(self, key: str) -> str:
        state = self._client.hget(self._rkey(key), "state")
        if state is None:
            return "CLOSED"
        return state.decode("utf-8") if isinstance(state, bytes) else str(state)


class RedisTTLCache:
    """Shared multi-worker tenant-isolated response cache backed by Redis."""

    def __init__(
        self,
        client: redis.Redis,  # type: ignore[type-arg]
        *,
        default_ttl_seconds: float = 300.0,
        max_entry_bytes: int = 65_536,
        prefix: str = "llmp:cache:",
    ) -> None:
        self._client = client
        self._ttl = int(default_ttl_seconds)
        self._max_entry_bytes = max_entry_bytes
        self._prefix = prefix

    def get(self, key: str) -> object | None:
        raw = self._client.get(f"{self._prefix}{key}")
        if raw is None:
            return None
        text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
        return ChatCompletionResponse.model_validate_json(text)

    def set(self, key: str, value: object, *, ttl_seconds: float | None = None) -> None:
        if not isinstance(value, ChatCompletionResponse):
            return
        serialized = value.model_dump_json()
        if len(serialized.encode("utf-8")) > self._max_entry_bytes:
            return
        ttl = int(ttl_seconds) if ttl_seconds is not None else self._ttl
        self._client.set(f"{self._prefix}{key}", serialized, ex=max(1, ttl))
