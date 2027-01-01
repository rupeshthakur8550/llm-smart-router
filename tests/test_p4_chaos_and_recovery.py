import asyncio
import os
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock
from uuid import uuid4

import anthropic
import httpx2
import pytest
import redis
from fastapi import HTTPException
from openai import APIConnectionError as OpenAIConnectionError
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError, OperationalError

from llm_playground.api.base import MAX_UPSTREAM_RESPONSE_BYTES, DiscoveredModel
from llm_playground.api.clients.anthropic import _map_anthropic_error
from llm_playground.api.clients.openai_compatible import _map_openai_error
from llm_playground.config import Settings
from llm_playground.dao.base import (
    CapabilityVerificationRecord,
    ConnectionRecord,
    UsageLogRecord,
)
from llm_playground.dao.postgres_dao import PostgresDAO
from llm_playground.db.postgres import PostgresDatabase
from llm_playground.helpers.egress import UpstreamResponseLimitError, _PinnedTransport
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.redis_state import (
    HierarchicalRedisRateLimiter,
    RedisConcurrencyLimiter,
)
from llm_playground.helpers.security import CredentialCipher
from llm_playground.routers.completions import _run_db_shielded
from llm_playground.schemas.keys import VirtualKeyCreateRequest
from llm_playground.services.governance_service import GovernanceService
from llm_playground.services.inference_service import InferenceService


def _get_live_pg_url() -> str | None:
    url = os.environ.get("TEST_POSTGRES_URL") or "postgresql+psycopg://localhost:5432/postgres"
    try:
        eng = create_engine(url, connect_args={"connect_timeout": 2})
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
        eng.dispose()
    except Exception:
        return None
    db_name = f"llmp_chaos_{uuid4().hex[:10]}"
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


def test_redis_flush_mid_lease_cancels_execution_with_shielded_accounting() -> None:
    client = _get_live_redis()
    if client is None:
        pytest.skip("Live Redis not available")

    prefix = f"llmp:chaos_lease:{uuid4().hex[:8]}:"
    limiter = RedisConcurrencyLimiter(client, global_limit=5, lease_ms=250, prefix=prefix)
    accounting_cleaned = False

    def _cleanup() -> None:
        nonlocal accounting_cleaned
        accounting_cleaned = True

    async def _run() -> None:
        async def _op() -> None:
            try:
                async with limiter.acquire(key="k-chaos", key_limit=5):
                    await asyncio.sleep(0.05)
                    # Simulate Redis restart / key flush wiping active lease
                    for k in client.scan_iter(f"{prefix}*"):
                        client.delete(k)
                    await asyncio.sleep(2.0)
            finally:
                await _run_db_shielded(_cleanup)

        with pytest.raises(asyncio.CancelledError):
            await _op()

    try:
        asyncio.run(_run())
        assert accounting_cleaned is True
    finally:
        for k in client.scan_iter(f"{prefix}*"):
            client.delete(k)


def test_postgres_deadlock_retry_recovers_without_duplicate_accounting() -> None:
    pg_url = _get_live_pg_url()
    if pg_url is None:
        pytest.skip("Live PostgreSQL not available")

    pg = PostgresDatabase(pg_url)
    try:
        dao = PostgresDAO(pg)
        attempts = 0

        class _FakeOrig(Exception):
            sqlstate = "40P01"

        def _flaky_tx(conn) -> str:  # type: ignore[no-untyped-def]
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise OperationalError("deadlock", {}, _FakeOrig("40P01"))
            return "ok"

        assert dao._run_tx(_flaky_tx) == "ok"
        assert attempts == 2
    finally:
        pg.close()
        _drop_pg_db(pg_url)


def test_postgres_settlement_requires_matching_reservation_and_rolls_back() -> None:
    pg_url = _get_live_pg_url()
    if pg_url is None:
        pytest.skip("Live PostgreSQL not available")

    pg = PostgresDatabase(pg_url)
    try:
        dao = PostgresDAO(pg)
        gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="settle")
        first = gov.create_key(VirtualKeyCreateRequest(name="first", max_tokens_budget=1000))
        second = gov.create_key(VirtualKeyCreateRequest(name="second", max_tokens_budget=1000))
        first_key = gov.authenticate_key(first.api_key)
        second_key = gov.authenticate_key(second.api_key)
        reservation = dao.reserve_budget(
            first_key.id, 100, reserve_tokens=20, user_id="alice", request_id="settle-1"
        )
        assert reservation is not None
        now = datetime.now(UTC)

        def _log(key_id, user_id="alice", log_id=None):  # type: ignore[no-untyped-def]
            return UsageLogRecord(
                id=log_id or uuid4(),
                request_id="http-request-id",
                virtual_key_id=key_id,
                user_id=user_id,
                model="gpt-4o-mini",
                provider_code="openai",
                prompt_tokens=4,
                completion_tokens=6,
                total_tokens=10,
                reserved_cost_micro_usd=100,
                actual_cost_micro_usd=50,
                status="success",
                created_at=now,
            )

        dao.settle_usage(_log(second_key.id), reservation_id=reservation)
        assert dao.list_usage_logs(first_key.id) == []
        assert dao.list_usage_logs(second_key.id) == []
        assert dao.get_virtual_key(first_key.id).reserved_tokens == 20  # type: ignore[union-attr]

        log_id = uuid4()
        with pg.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO usage_logs (id, request_id, tenant_id, project_id, "
                    "virtual_key_id, user_id, model, provider_code, status, created_at) "
                    "VALUES (:id, 'other', 'default', 'default', :kid, 'alice', "
                    "'gpt-4o-mini', 'openai', 'success', :now)"
                ),
                {"id": str(log_id), "kid": str(first_key.id), "now": now},
            )
        with pytest.raises(IntegrityError):
            dao.settle_usage(_log(first_key.id, log_id=log_id), reservation_id=reservation)
        assert dao.get_virtual_key(first_key.id).reserved_tokens == 20  # type: ignore[union-attr]

        dao.settle_usage(_log(first_key.id, "mallory"), reservation_id=reservation)
        dao.settle_usage(_log(first_key.id), reservation_id=reservation)
        key = dao.get_virtual_key(first_key.id)
        assert key is not None and key.tokens_used == 10 and key.reserved_tokens == 0
        assert len(dao.list_usage_logs(first_key.id)) == 2  # existing collision row + settlement
        assert dao.list_usage_logs(first_key.id)[0].user_id == "alice"
    finally:
        pg.close()
        _drop_pg_db(pg_url)


def test_postgres_late_reconciliation_is_exactly_once() -> None:
    pg_url = _get_live_pg_url()
    if pg_url is None:
        pytest.skip("Live PostgreSQL not available")
    pg = PostgresDatabase(pg_url)
    try:
        dao = PostgresDAO(pg)
        gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="late")
        created = gov.create_key(VirtualKeyCreateRequest(name="late", max_tokens_budget=1000))
        reservation = dao.reserve_budget(
            created.id, 20, reserve_tokens=100, request_id="exec_late:att:1", ttl_seconds=-1
        )
        assert reservation is not None
        with pg.engine.begin() as conn:
            conn.execute(
                text("UPDATE usage_reservations SET status = 'UNCERTAIN' WHERE id = :rid"),
                {"rid": str(reservation)},
            )
        assert dao.expire_stale_reservations() == 1
        reconciliation_id = uuid4()
        kwargs = {
            "reconciliation_id": reconciliation_id,
            "model": "verified-model",
            "provider_code": "openai",
            "actual_tokens": 70,
            "actual_cost_micro_usd": 15,
        }
        assert dao.reconcile_uncertain_usage(reservation, **kwargs)
        assert not dao.reconcile_uncertain_usage(reservation, **kwargs)
        key = dao.get_virtual_key(created.id)
        assert key is not None and key.tokens_used == 70 and key.cost_used_micro_usd == 15
        logs = dao.list_usage_logs(created.id)
        assert {log.status for log in logs} == {"settled_uncertain", "late_adjustment"}
    finally:
        pg.close()
        _drop_pg_db(pg_url)


def test_credential_rotation_invalidates_capabilities_and_blocks_stale_dispatch() -> None:
    pg_url = _get_live_pg_url()
    if pg_url is None:
        pytest.skip("Live PostgreSQL not available")

    pg = PostgresDatabase(pg_url)
    try:
        dao = PostgresDAO(pg)
        settings = Settings(encryption_key="chaos-secret", allow_private_base_urls=True)
        cipher = CredentialCipher(settings.encryption_key)
        from llm_playground.services.connection_service import ConnectionService

        conn_svc = ConnectionService(dao=dao, cipher=cipher, settings=settings)
        inf_svc = InferenceService(dao=dao, connection_service=conn_svc, settings=settings)

        now = datetime.now(UTC)
        cid = uuid4()
        conn = ConnectionRecord(
            id=cid,
            tenant_id="default",
            provider_code="openai",
            connection_name="Rot",
            base_url="https://api.openai.com/v1",
            encrypted_api_key=cipher.encrypt("sk-1"),
            masked_api_key="sk-...1",
            additional_config={},
            connection_status="connected",
            last_verified_at=now,
            created_at=now,
            updated_at=now,
        )
        dao.add_connection(conn)
        dao.upsert_models(conn, [DiscoveredModel(model_id="gpt-4o-mini", display_name="Mini")])
        dao.update_model_access_status(cid, "gpt-4o-mini", "VERIFIED", latency_ms=20)
        dao.upsert_capability_verification(
            CapabilityVerificationRecord(
                id=uuid4(),
                connection_id=cid,
                connection_version=1,
                model_id="gpt-4o-mini",
                capability="chat",
                status="VERIFIED",
                verified_at=now,
                expires_at=now + timedelta(hours=1),
                latency_ms=20,
            )
        )

        # Rotate credentials -> invalidates models & increments connection_version
        dao.invalidate_connection_models(cid, tenant_id="default")
        with pytest.raises(HTTPException) as exc_info:
            inf_svc.resolve_route_decision(
                requested_model="auto",
                messages=[{"role": "user", "content": "hello world"}],
                tenant_id="default",
            )
        assert exc_info.value.status_code == 503
    finally:
        pg.close()
        _drop_pg_db(pg_url)


def test_pinned_transport_rejects_oversized_content_length_before_deserialization() -> None:
    transport = _PinnedTransport("93.184.216.34")
    fake_resp = MagicMock(spec=httpx2.Response)
    fake_resp.headers = httpx2.Headers({"content-length": str(MAX_UPSTREAM_RESPONSE_BYTES + 1)})

    async def _fake_aclose() -> None:
        return None

    fake_resp.aclose = _fake_aclose

    async def _run() -> None:
        # Patch parent handle_async_request on the instance's base class call
        orig = httpx2.AsyncHTTPTransport.handle_async_request

        async def _mock_super(self, request):  # type: ignore[no-untyped-def]
            return fake_resp

        httpx2.AsyncHTTPTransport.handle_async_request = _mock_super  # type: ignore[method-assign]
        try:
            req = httpx2.Request("POST", "https://api.openai.com/v1/chat/completions")
            with pytest.raises(httpx2.TransportError, match="exceeds limit"):
                await transport.handle_async_request(req)
        finally:
            httpx2.AsyncHTTPTransport.handle_async_request = orig  # type: ignore[method-assign]

    asyncio.run(_run())


@pytest.mark.parametrize(
    ("headers", "chunks", "error"),
    [
        ({}, [b"x" * 7, b"y" * 7], "body exceeds"),
        ({"content-length": "3"}, [b"x" * 7, b"y" * 7], "body exceeds"),
        ({"transfer-encoding": "chunked"}, [b"x" * 7, b"y" * 7], "body exceeds"),
        ({"content-encoding": "gzip"}, [b"x"], "Compressed"),
        ({"content-encoding": "br"}, [b"x"], "Compressed"),
        (
            {"content-type": "text/event-stream"},
            [b"data: " + b"x" * MAX_UPSTREAM_RESPONSE_BYTES],
            "body exceeds",
        ),
    ],
)
def test_pinned_transport_limits_untrusted_response_before_sdk_parse(
    monkeypatch: pytest.MonkeyPatch,
    headers: dict[str, str],
    chunks: list[bytes],
    error: str,
) -> None:
    class _Chunks(httpx2.AsyncByteStream):
        async def __aiter__(self):  # type: ignore[no-untyped-def]
            for chunk in chunks:
                yield chunk

    async def _mock_super(self, request):  # type: ignore[no-untyped-def]
        return httpx2.Response(200, headers=headers, stream=_Chunks())

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", _mock_super)

    async def _run() -> None:
        transport = _PinnedTransport("93.184.216.34", max_response_bytes=10)
        request = httpx2.Request("POST", "https://api.example.com/v1/chat/completions")
        if "Compressed" in error:
            with pytest.raises(httpx2.TransportError, match=error):
                await transport.handle_async_request(request)
        else:
            response = await transport.handle_async_request(request)
            with pytest.raises(httpx2.TransportError, match=error):
                async for _ in response.aiter_raw():
                    pass
        assert request.headers["Accept-Encoding"] == "identity"

    asyncio.run(_run())


def test_pinned_transport_rejects_oversized_sse_event_across_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from llm_playground.api.base import MAX_SSE_EVENT_BYTES

    class _Chunks(httpx2.AsyncByteStream):
        async def __aiter__(self):  # type: ignore[no-untyped-def]
            yield b"data: " + b"x" * (MAX_SSE_EVENT_BYTES // 2)
            yield b"x" * (MAX_SSE_EVENT_BYTES // 2)

    async def _mock_super(self, request):  # type: ignore[no-untyped-def]
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=_Chunks())

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", _mock_super)

    async def _run() -> None:
        transport = _PinnedTransport("93.184.216.34")
        response = await transport.handle_async_request(
            httpx2.Request("POST", "https://api.example.com/v1/chat/completions")
        )
        with pytest.raises(httpx2.TransportError, match="SSE event exceeds"):
            async for _ in response.aiter_raw():
                pass

    asyncio.run(_run())


def test_sdk_wrappers_map_transport_size_rejection_to_non_retryable_error() -> None:
    request = httpx2.Request("POST", "https://api.example.com/v1/chat/completions")
    try:
        raise OpenAIConnectionError(request=request) from UpstreamResponseLimitError("too large")
    except OpenAIConnectionError as exc:
        mapped = _map_openai_error(exc)
        assert mapped.status_code == 502 and mapped.code == "BAD_UPSTREAM_RESPONSE"
    try:
        raise anthropic.APIConnectionError(request=request) from UpstreamResponseLimitError(
            "too large"
        )
    except anthropic.APIConnectionError as exc:
        mapped = _map_anthropic_error(exc)
        assert mapped.status_code == 502 and mapped.code == "BAD_UPSTREAM_RESPONSE"


def test_mandatory_redis_unavailable_fails_closed_503() -> None:
    bad_client = redis.Redis.from_url("redis://127.0.0.1:6399/0", socket_connect_timeout=0.1)
    hrl = HierarchicalRedisRateLimiter(bad_client, fail_closed=True)
    with pytest.raises(HTTPException) as exc_info:
        hrl.check_scopes([("global", 10, 1)])
    assert exc_info.value.status_code == 503


def test_postgres_worker_crash_in_flight_settlement_on_expiry() -> None:
    pg_url = _get_live_pg_url()
    if pg_url is None:
        pytest.skip("Live PostgreSQL not available")

    pg = PostgresDatabase(pg_url)
    try:
        dao = PostgresDAO(pg)
        gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="crash")
        created = gov.create_key(
            VirtualKeyCreateRequest(name="Crash Key", max_cost_usd=1.0, max_tokens_budget=1000)
        )
        rec = gov.authenticate_key(created.api_key)
        rid = dao.reserve_budget(
            rec.id, 5000, reserve_tokens=100, user_id="u1", request_id="crash-1", ttl_seconds=60
        )
        assert rid is not None
        assert dao.mark_reservation_in_flight(rid) is True
        with pg.engine.begin() as conn:
            conn.execute(
                text("UPDATE usage_reservations SET expires_at = :past WHERE id = :rid"),
                {"past": datetime.now(UTC) - timedelta(seconds=5), "rid": str(rid)},
            )
        assert dao.expire_stale_reservations() == 1
        after = dao.get_virtual_key(rec.id)
        assert after is not None
        assert after.tokens_used == 100
        assert after.cost_used_micro_usd == 5000
        assert after.reserved_tokens == 0
    finally:
        pg.close()
        _drop_pg_db(pg_url)
