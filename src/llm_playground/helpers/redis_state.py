import asyncio
import contextlib
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import anyio
import redis
from fastapi import HTTPException

from llm_playground.schemas.completions import ChatCompletionResponse

# Atomic Redis Lua refund for rolling back partial multi-scope acquisitions.
_TOKEN_BUCKET_REFUND_LUA = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local cost = tonumber(ARGV[2])
local tokens = tonumber(redis.call('HGET', key, 'tokens'))
if tokens ~= nil then
    tokens = math.min(capacity, tokens + cost)
    redis.call('HSET', key, 'tokens', tostring(tokens))
end
return 1
"""

# Atomic Redis Lua circuit-breaker probe gate: returns {allowed (1|0), probe_gen}.
_CB_ALLOW_LUA = """
local key = KEYS[1]
local recovery_sec = tonumber(ARGV[1])
local now_sec = tonumber(ARGV[2])
local probe_lease_sec = tonumber(ARGV[3])

local state = redis.call('HGET', key, 'state')
if not state or state == 'CLOSED' then
    return {1, 0}
end
if state == 'OPEN' then
    local opened_at = tonumber(redis.call('HGET', key, 'opened_at') or '0')
    if (now_sec - opened_at) >= recovery_sec then
        local lease_until = tostring(now_sec + probe_lease_sec)
        local gen = redis.call('HINCRBY', key, 'probe_gen', 1)
        redis.call('HSET', key, 'state', 'HALF_OPEN', 'probe_until', lease_until)
        return {1, gen}
    end
    return {0, 0}
end
if state == 'HALF_OPEN' then
    local probe_until = tonumber(redis.call('HGET', key, 'probe_until') or '0')
    if now_sec >= probe_until then
        local gen = redis.call('HINCRBY', key, 'probe_gen', 1)
        redis.call('HSET', key, 'probe_until', tostring(now_sec + probe_lease_sec))
        return {1, gen}
    end
    return {0, 0}
end
return {1, 0}
"""

# Atomic Redis Lua singleflight lock release: only deletes if token matches.
_FLIGHT_RELEASE_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""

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
local removed_g = redis.call('ZREM', KEYS[1], ARGV[1])
local removed_s = redis.call('ZREM', KEYS[2], ARGV[1])
if removed_g > 0 or removed_s > 0 then
    return 1
end
return 0
"""

_RENEW_PERMIT_LUA = """
local global_key = KEYS[1]
local scope_key = KEYS[2]
local permit_id = ARGV[1]
local now_ms = tonumber(ARGV[2])
local lease_ms = tonumber(ARGV[3])
local exp_ms = now_ms + lease_ms

local score = redis.call('ZSCORE', global_key, permit_id)
if not score or tonumber(score) <= now_ms then
    return 0
end
redis.call('ZADD', global_key, exp_ms, permit_id)
redis.call('PEXPIRE', global_key, lease_ms + 5000)
if redis.call('ZSCORE', scope_key, permit_id) then
    redis.call('ZADD', scope_key, exp_ms, permit_id)
    redis.call('PEXPIRE', scope_key, lease_ms + 5000)
end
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

        try:
            res = self._script(
                keys=[f"{self._prefix}{bucket_key}"],
                args=[capacity, refill_per_ms, cost, now_ms, ttl_ms],
            )
        except redis.RedisError as exc:
            raise HTTPException(
                status_code=503,
                detail="Distributed rate limiter is temporarily unavailable.",
            ) from exc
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
        self._renew_script = client.register_script(_RENEW_PERMIT_LUA)

    def renew_permit(self, *, key: str, permit_id: str) -> bool:
        """Ownership-checked lease renewal; returns False if the lease already expired."""
        global_key = f"{self._prefix}global"
        scope_key = f"{self._prefix}key:{key}"
        now_ms = int(time.time() * 1000)
        res = self._renew_script(
            keys=[global_key, scope_key],
            args=[permit_id, now_ms, self._lease_ms],
        )
        return int(res) == 1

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
        try:
            res = await asyncio.to_thread(
                self._acquire_script,
                keys=[global_key, scope_key],
                args=[self._global_limit, key_limit or 0, permit_id, now_ms, self._lease_ms],
            )
        except redis.RedisError as exc:
            raise HTTPException(
                status_code=503,
                detail="Distributed concurrency limiter is temporarily unavailable.",
            ) from exc
        if int(res[0]) != 1:
            status_code = int(res[1])
            detail = (
                "Gateway concurrency capacity reached."
                if status_code == 503
                else "Too many concurrent requests for this virtual key."
            )
            raise HTTPException(status_code=status_code, detail=detail)

        owner_task = asyncio.current_task()

        async def _heartbeat() -> None:
            interval = max(0.05, self._lease_ms / 3000.0)
            while True:
                await asyncio.sleep(interval)
                try:
                    renewed = await asyncio.wait_for(
                        asyncio.to_thread(self.renew_permit, key=key, permit_id=permit_id),
                        timeout=2.0,
                    )
                    if not renewed:
                        if owner_task is not None and not owner_task.done():
                            owner_task.cancel()
                        return
                except Exception:
                    if owner_task is not None and not owner_task.done():
                        owner_task.cancel()
                    return

        hb_task = asyncio.create_task(_heartbeat())
        try:
            yield
        finally:
            hb_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await hb_task
            with anyio.CancelScope(shield=True), contextlib.suppress(redis.RedisError):
                await asyncio.to_thread(
                    self._release_script, keys=[global_key, scope_key], args=[permit_id]
                )


class HierarchicalRedisRateLimiter:
    """Atomic multi-scope Redis rate limiter with rollback on partial rejection.

    Each scope uses an independent per-key Lua call so operations remain compatible
    with Redis Cluster hash slots while still rolling back earlier scopes if a later
    scope rejects. Fails closed (HTTP 503) when Redis is unavailable.
    """

    def __init__(
        self,
        client: redis.Redis,  # type: ignore[type-arg]
        *,
        prefix: str = "llmp:hrl:",
        fail_closed: bool = True,
    ) -> None:
        self._client = client
        self._prefix = prefix
        self._fail_closed = fail_closed
        self._consume = client.register_script(_TOKEN_BUCKET_LUA)
        self._refund = client.register_script(_TOKEN_BUCKET_REFUND_LUA)

    def check_scopes(
        self,
        scopes: list[tuple[str, int, int]],
        *,
        window_seconds: int = 60,
        request_id: str | None = None,
    ) -> tuple[bool, int, str | None]:
        """Atomically acquire tokens across [(scope_key, limit, cost), ...].

        Returns (allowed, retry_after_ms, failed_scope). Uses per-key Lua scripts
        for Redis Cluster compatibility; rolls back previously debited scopes with
        idempotent refund guards if a later scope rejects.
        """
        if not scopes:
            return True, 0, None
        req_id = request_id or uuid.uuid4().hex
        now_ms = int(time.time() * 1000)
        ttl_ms = max(2000, window_seconds * 2000)
        debited: list[tuple[str, int, int]] = []
        try:
            for scope_key, limit, cost in scopes:
                if limit <= 0:
                    self._refund_debited(debited, req_id)
                    return False, window_seconds * 1000, scope_key
                refill_per_ms = limit / (window_seconds * 1000.0)
                rkey = f"{self._prefix}{scope_key}"
                res = self._consume(
                    keys=[rkey],
                    args=[limit, refill_per_ms, cost, now_ms, ttl_ms],
                )
                if int(res[0]) != 1:
                    retry_ms = int(res[1])
                    self._refund_debited(debited, req_id)
                    return False, retry_ms, scope_key
                debited.append((scope_key, limit, cost))
            return True, 0, None
        except redis.RedisError as exc:
            if self._fail_closed:
                raise HTTPException(
                    status_code=503,
                    detail="Mandatory distributed rate limiter is unavailable.",
                ) from exc
            return True, 0, None

    def refund_scope(
        self,
        *,
        scope_key: str,
        limit: int,
        cost: int,
        refund_id: str,
    ) -> bool:
        """Idempotently refund a single scope once per refund_id (bounded retry)."""
        guard_key = f"{self._prefix}refund:{refund_id}:{scope_key}"
        for _ in range(2):
            try:
                if not self._client.set(guard_key, "1", nx=True, ex=120):
                    return False
                self._refund(keys=[f"{self._prefix}{scope_key}"], args=[limit, cost])
                return True
            except redis.RedisError:
                continue
        return False

    def _refund_debited(self, debited: list[tuple[str, int, int]], req_id: str) -> None:
        for prev_key, prev_limit, prev_cost in debited:
            self.refund_scope(
                scope_key=prev_key,
                limit=prev_limit,
                cost=prev_cost,
                refund_id=req_id,
            )


class RedisCircuitBreaker:
    """Shared multi-worker provider circuit breaker backed by Redis hashes."""

    def __init__(
        self,
        client: redis.Redis,  # type: ignore[type-arg]
        *,
        failure_threshold: int = 5,
        recovery_seconds: float = 30.0,
        probe_lease_seconds: float = 10.0,
        prefix: str = "llmp:cb:",
    ) -> None:
        self._client = client
        self._threshold = failure_threshold
        self._recovery_seconds = recovery_seconds
        self._probe_lease_seconds = probe_lease_seconds
        self._prefix = prefix
        self._allow_script = client.register_script(_CB_ALLOW_LUA)

    def _rkey(self, key: str) -> str:
        return f"{self._prefix}{key}"

    def allow_request_with_generation(self, key: str) -> tuple[bool, int]:
        """Return (allowed, probe_generation). probe_generation > 0 for HALF_OPEN probes."""
        try:
            res = self._allow_script(
                keys=[self._rkey(key)],
                args=[self._recovery_seconds, time.time(), self._probe_lease_seconds],
            )
        except redis.RedisError:
            return False, 0
        if isinstance(res, (list, tuple)):
            return int(res[0]) == 1, int(res[1])
        return int(res) == 1, 0

    def allow_request(self, key: str) -> bool:
        allowed, _ = self.allow_request_with_generation(key)
        return allowed

    def record_success(self, key: str, *, probe_gen: int | None = None) -> None:
        rkey = self._rkey(key)
        with contextlib.suppress(redis.RedisError):
            if probe_gen is not None and probe_gen > 0:
                state = self._client.hget(rkey, "state")
                state_str = state.decode("utf-8") if isinstance(state, bytes) else str(state or "")
                if state_str == "HALF_OPEN":
                    cur_gen = self._client.hget(rkey, "probe_gen")
                    cur_int = int(
                        cur_gen.decode("utf-8") if isinstance(cur_gen, bytes) else cur_gen or 0
                    )
                    if cur_int != probe_gen:
                        return
            self._client.delete(rkey)

    def record_failure(self, key: str, *, probe_gen: int | None = None) -> None:
        rkey = self._rkey(key)
        with contextlib.suppress(redis.RedisError):
            state = self._client.hget(rkey, "state")
            state_str = state.decode("utf-8") if isinstance(state, bytes) else str(state or "")
            if probe_gen is not None and probe_gen > 0 and state_str == "HALF_OPEN":
                cur_gen = self._client.hget(rkey, "probe_gen")
                cur_int = int(
                    cur_gen.decode("utf-8") if isinstance(cur_gen, bytes) else cur_gen or 0
                )
                if cur_int != probe_gen:
                    return
            failures = int(self._client.hincrby(rkey, "failures", 1))
            if failures >= self._threshold or state_str == "HALF_OPEN":
                self._client.hset(
                    rkey,
                    mapping={"state": "OPEN", "opened_at": str(time.time())},
                )
            self._client.expire(rkey, max(1, int(self._recovery_seconds * 4)))

    def get_state(self, key: str) -> str:
        try:
            state = self._client.hget(self._rkey(key), "state")
        except redis.RedisError:
            return "OPEN"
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
        self._release_flight_script = client.register_script(_FLIGHT_RELEASE_LUA)

    def get(self, key: str) -> object | None:
        try:
            raw = self._client.get(f"{self._prefix}{key}")
        except redis.RedisError:
            return None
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
        with contextlib.suppress(redis.RedisError):
            self._client.set(f"{self._prefix}{key}", serialized, ex=max(1, ttl))

    def acquire_flight_lock(self, key: str, *, ttl_seconds: int = 10) -> str | None:
        """Acquire a singleflight stampede-protection lock; returns token or None."""
        token = uuid.uuid4().hex
        try:
            acquired = self._client.set(
                f"{self._prefix}flight:{key}", token, nx=True, ex=max(1, ttl_seconds)
            )
        except redis.RedisError:
            return None
        return token if acquired else None

    def release_flight_lock(self, key: str, token: str) -> None:
        """Atomically release singleflight lock only if still owned by token."""
        with contextlib.suppress(redis.RedisError):
            self._release_flight_script(keys=[f"{self._prefix}flight:{key}"], args=[token])
