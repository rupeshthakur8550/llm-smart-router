from functools import lru_cache
from typing import Annotated

import redis
from fastapi import Depends

from llm_playground.config import get_settings
from llm_playground.dao.base import ConnectionDAO
from llm_playground.dao.postgres_dao import PostgresDAO
from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database
from llm_playground.db.postgres import PostgresDatabase
from llm_playground.helpers.auth import RequestPrincipal, get_management_principal
from llm_playground.helpers.circuit_breaker import ProviderCircuitBreaker
from llm_playground.helpers.concurrency import ConcurrencyLimiter
from llm_playground.helpers.fair_scheduler import (
    WeightedDeficitScheduler,
    WorkloadIsolationGuard,
)
from llm_playground.helpers.observability import ObservabilityManager
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.redis_state import (
    HierarchicalRedisRateLimiter,
    RedisCircuitBreaker,
    RedisConcurrencyLimiter,
    RedisTokenBucketLimiter,
    RedisTTLCache,
)
from llm_playground.helpers.response_cache import TTLCache
from llm_playground.helpers.security import CredentialCipher
from llm_playground.services.connection_service import ConnectionService
from llm_playground.services.governance_service import GovernanceService
from llm_playground.services.inference_service import InferenceService


@lru_cache
def get_database() -> Database:
    """Return singleton SQLite Database instance."""
    settings = get_settings()
    return Database(settings.database_path)


@lru_cache
def get_postgres_database() -> PostgresDatabase:
    """Return singleton pooled PostgreSQL database instance."""
    settings = get_settings()
    if settings.database_url is None:
        raise RuntimeError("DATABASE_URL must be configured for PostgreSQL.")
    return PostgresDatabase(
        settings.database_url,
        pool_size=settings.pg_pool_size,
        max_overflow=settings.pg_max_overflow,
        pool_timeout=settings.pg_pool_timeout_seconds,
        statement_timeout_ms=settings.pg_statement_timeout_ms,
        lock_timeout_ms=settings.pg_lock_timeout_ms,
        auto_create_schema=(settings.environment != "production"),
    )


@lru_cache
def get_dao() -> ConnectionDAO:
    """Select PostgresDAO when DATABASE_URL is configured, else SqliteDAO."""
    settings = get_settings()
    if settings.database_url:
        return PostgresDAO(get_postgres_database())
    return SqliteDAO(get_database())


@lru_cache
def get_cipher() -> CredentialCipher:
    """Return singleton credential cipher initialized from settings."""
    settings = get_settings()
    return CredentialCipher(settings.encryption_key)


@lru_cache
def get_redis_client() -> redis.Redis | None:  # type: ignore[type-arg]
    """Return singleton Redis client when REDIS_URL is configured."""
    settings = get_settings()
    if not settings.redis_url:
        return None
    return redis.Redis.from_url(settings.redis_url, decode_responses=False)


@lru_cache
def get_rate_limiter() -> TokenBucketLimiter | RedisTokenBucketLimiter:
    """Return Redis Lua limiter when REDIS_URL is set, else in-memory TokenBucketLimiter."""
    client = get_redis_client()
    if client is not None:
        return RedisTokenBucketLimiter(client)
    return TokenBucketLimiter()


@lru_cache
def get_response_cache() -> TTLCache | RedisTTLCache:
    """Return Redis shared cache when REDIS_URL is set, else local LRU TTLCache."""
    client = get_redis_client()
    if client is not None:
        return RedisTTLCache(client)
    return TTLCache()


@lru_cache
def get_concurrency_limiter() -> ConcurrencyLimiter | RedisConcurrencyLimiter:
    """Return Redis distributed permits when REDIS_URL is set, else local ConcurrencyLimiter."""
    client = get_redis_client()
    if client is not None:
        return RedisConcurrencyLimiter(client)
    return ConcurrencyLimiter()


@lru_cache
def get_circuit_breaker() -> ProviderCircuitBreaker | RedisCircuitBreaker:
    """Return Redis shared circuit breaker when REDIS_URL is set, else local."""
    client = get_redis_client()
    if client is not None:
        return RedisCircuitBreaker(client)
    return ProviderCircuitBreaker()


@lru_cache
def get_fair_scheduler() -> WeightedDeficitScheduler:
    """Return singleton WeightedDeficitScheduler for tenant-fair admission."""
    return WeightedDeficitScheduler()


@lru_cache
def get_workload_guard() -> WorkloadIsolationGuard:
    """Return singleton WorkloadIsolationGuard isolating chat/stream/embeddings/probes."""
    return WorkloadIsolationGuard()


@lru_cache
def get_hierarchical_limiter() -> HierarchicalRedisRateLimiter | None:
    """Return HierarchicalRedisRateLimiter when Redis is configured."""
    client = get_redis_client()
    if client is not None:
        return HierarchicalRedisRateLimiter(client)
    return None


@lru_cache
def get_observability() -> ObservabilityManager:
    """Return singleton ObservabilityManager (OTel + Langfuse + JSON logging)."""
    return ObservabilityManager(get_settings())


def get_connection_service() -> ConnectionService:
    """FastAPI dependency returning ConnectionService."""
    return ConnectionService(
        dao=get_dao(),
        cipher=get_cipher(),
        settings=get_settings(),
    )


def get_governance_service() -> GovernanceService:
    """FastAPI dependency returning GovernanceService."""
    settings = get_settings()
    return GovernanceService(
        dao=get_dao(),
        limiter=get_rate_limiter(),  # type: ignore[arg-type]
        key_pepper=settings.key_hash_pepper,
    )


def get_inference_service() -> InferenceService:
    """FastAPI dependency returning InferenceService."""
    settings = get_settings()
    conn_service = get_connection_service()
    return InferenceService(
        dao=get_dao(),
        connection_service=conn_service,
        settings=settings,
        cache=get_response_cache(),  # type: ignore[arg-type]
        circuit_breaker=get_circuit_breaker(),  # type: ignore[arg-type]
    )


DaoDep = Annotated[ConnectionDAO, Depends(get_dao)]
ConcurrencyDep = Annotated[ConcurrencyLimiter, Depends(get_concurrency_limiter)]
FairSchedulerDep = Annotated[WeightedDeficitScheduler, Depends(get_fair_scheduler)]
WorkloadGuardDep = Annotated[WorkloadIsolationGuard, Depends(get_workload_guard)]
ObservabilityDep = Annotated[ObservabilityManager, Depends(get_observability)]
ManagementPrincipalDep = Annotated[RequestPrincipal, Depends(get_management_principal)]
ConnectionServiceDep = Annotated[ConnectionService, Depends(get_connection_service)]
GovernanceServiceDep = Annotated[GovernanceService, Depends(get_governance_service)]
InferenceServiceDep = Annotated[InferenceService, Depends(get_inference_service)]
