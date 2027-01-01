"""Focused P4 authorization and cleanup regressions."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException

from llm_playground.api.base import DiscoveredModel
from llm_playground.config import Settings
from llm_playground.dao.base import CapabilityVerificationRecord, ConnectionRecord, InMemoryDAO
from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.security import CredentialCipher
from llm_playground.schemas.keys import VirtualKeyCreateRequest
from llm_playground.services.connection_service import ConnectionService
from llm_playground.services.governance_service import GovernanceService
from llm_playground.services.inference_service import InferenceService


def _service(model_type: str = "chat") -> tuple[InferenceService, InMemoryDAO, ConnectionRecord]:
    dao = InMemoryDAO()
    now = datetime.now(UTC)
    record = ConnectionRecord(
        id=uuid4(),
        provider_code="openai",
        connection_name="test",
        base_url="https://api.example.com/v1",
        encrypted_api_key="test",
        masked_api_key="test",
        additional_config={},
        connection_status="connected",
        last_verified_at=now,
        created_at=now,
        updated_at=now,
    )
    dao.add_connection(record)
    capability = "embeddings" if model_type == "embedding" else "chat"
    dao.upsert_models(
        record,
        [
            DiscoveredModel(
                model_id="test-model",
                display_name="test-model",
                model_type=model_type,
                context_window=4096,
                capabilities={capability: True},
            )
        ],
    )
    dao.update_model_access_status(record.id, "test-model", "VERIFIED", latency_ms=1)
    dao.upsert_capability_verification(
        CapabilityVerificationRecord(
            id=uuid4(),
            connection_id=record.id,
            connection_version=record.connection_version,
            model_id="test-model",
            capability=capability,
            status="VERIFIED",
            verified_at=now,
            expires_at=now + timedelta(hours=1),
        )
    )
    settings = Settings(_env_file=None)
    connection_service = ConnectionService(
        dao=dao, cipher=CredentialCipher("test"), settings=settings
    )
    return (
        InferenceService(dao=dao, connection_service=connection_service, settings=settings),
        dao,
        record,
    )


@pytest.mark.parametrize("defect", ["denied", "disabled", "stale", "unsupported", "tenant"])
def test_explicit_chat_rejects_ineligible_model_before_adapter(defect: str) -> None:
    service, dao, record = _service()
    model = dao.get_model(record.id, "test-model")
    assert model is not None
    if defect == "denied":
        model.access_status = "ACCESS_DENIED"
    elif defect == "disabled":
        model.is_enabled = False
    elif defect == "stale":
        model.last_tested_at = datetime.now(UTC) - timedelta(days=2)
    elif defect == "unsupported":
        model.capabilities["chat"] = False
    tenant_id = "other" if defect == "tenant" else "default"
    with pytest.raises(HTTPException):
        service.resolve_route_decision(
            requested_model="test-model",
            messages=[{"role": "user", "content": "hi"}],
            tenant_id=tenant_id,
            connection_id=record.id,
        )


def test_embedding_requires_matching_fresh_capability_evidence() -> None:
    service, dao, record = _service("embedding")
    decision = service.resolve_embedding_decision(
        requested_model="test-model", connection_id=record.id
    )
    assert decision.connection_id == record.id
    evidence = dao.get_capability_verification(record.id, "test-model", "embeddings")
    assert evidence is not None
    evidence.connection_version += 1
    with pytest.raises(HTTPException, match="Capability verification is stale"):
        service.resolve_embedding_decision(requested_model="test-model", connection_id=record.id)


def test_changed_connection_is_rejected_before_dispatch() -> None:
    service, _, record = _service()
    decision = service.resolve_route_decision(
        requested_model="test-model",
        messages=[{"role": "user", "content": "hi"}],
        connection_id=record.id,
    )
    record.connection_version += 1
    with pytest.raises(HTTPException, match="Connection changed"):
        asyncio.run(asyncio.to_thread(service._adapter_for_decision, decision, tenant_id="default"))


def test_late_reconciliation_is_auditable_and_exactly_once(tmp_path: Path) -> None:
    dao = SqliteDAO(Database(str(tmp_path / "ledger.db")))
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="test")
    created = gov.create_key(VirtualKeyCreateRequest(name="ledger", max_tokens_budget=1000))
    reservation = dao.reserve_budget(
        created.id, 20, reserve_tokens=100, request_id="exec_one:att:1", ttl_seconds=-1
    )
    assert reservation is not None
    assert dao.mark_reservation_in_flight(reservation) is False  # expired before dispatch
    # Simulate a dispatched request whose lease expires while billing is uncertain.
    dao._db.conn.execute(
        "UPDATE usage_reservations SET status = 'UNCERTAIN' WHERE id = ?",
        (str(reservation),),
    )
    dao._db.conn.commit()
    assert dao.expire_stale_reservations() == 1
    original = dao.list_usage_logs(created.id)
    assert len(original) == 1 and original[0].status == "settled_uncertain"
    assert original[0].total_tokens == 100

    adjustment = uuid4()
    kwargs = {
        "reconciliation_id": adjustment,
        "model": "verified-model",
        "provider_code": "openai",
        "actual_tokens": 70,
        "actual_cost_micro_usd": 15,
    }
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(
            pool.map(lambda _: dao.reconcile_uncertain_usage(reservation, **kwargs), range(2))
        )
    assert sorted(outcomes) == [False, True]
    assert dao.reconcile_uncertain_usage(reservation, **kwargs) is False
    key = dao.get_virtual_key(created.id)
    assert key is not None and key.tokens_used == 70 and key.cost_used_micro_usd == 15
    logs = dao.list_usage_logs(created.id)
    assert len(logs) == 2
    assert original[0] in logs
    assert any(log.id == adjustment and log.total_tokens == -30 for log in logs)


def test_late_reconciliation_records_overage_without_clamping(tmp_path: Path) -> None:
    dao = SqliteDAO(Database(str(tmp_path / "overage.db")))
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="test")
    created = gov.create_key(VirtualKeyCreateRequest(name="ledger", max_tokens_budget=100))
    reservation = dao.reserve_budget(
        created.id, 5, reserve_tokens=90, request_id="exec_two:att:1", ttl_seconds=-1
    )
    assert reservation is not None
    dao._db.conn.execute(
        "UPDATE usage_reservations SET status = 'UNCERTAIN' WHERE id = ?",
        (str(reservation),),
    )
    dao._db.conn.commit()
    assert dao.expire_stale_reservations() == 1
    assert dao.reconcile_uncertain_usage(
        reservation,
        reconciliation_id=uuid4(),
        model="verified-model",
        provider_code="openai",
        actual_tokens=140,
        actual_cost_micro_usd=10,
    )
    key = dao.get_virtual_key(created.id)
    assert key is not None and key.tokens_used == 140
    assert dao.reserve_budget(created.id, 0, reserve_tokens=1) is None


def test_unbudgeted_request_still_creates_durable_attempt_record(tmp_path: Path) -> None:
    dao = SqliteDAO(Database(str(tmp_path / "unbudgeted.db")))
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="test")
    created = gov.create_key(VirtualKeyCreateRequest(name="unbudgeted"))
    key = gov.authenticate_key(created.api_key)
    reservation, amount, tokens = gov.authorize_resolved_request(
        record=key,
        resolved_model="gpt-4o-mini",
        user_id="test-user",
        input_tokens=10,
        max_output_tokens=10,
        request_id="exec_unbudgeted:att:1",
    )
    assert reservation is not None and amount > 0 and tokens == 20
    row = dao._db.conn.execute(
        "SELECT request_id, status FROM usage_reservations WHERE id = ?",
        (str(reservation),),
    ).fetchone()
    assert row is not None and row["request_id"] == "exec_unbudgeted:att:1"
    assert row["status"] == "PENDING"
    gov.release_reservation(key.id, amount, reserved_tokens=tokens, reservation_id=reservation)
    status = dao._db.conn.execute(
        "SELECT status FROM usage_reservations WHERE id = ?", (str(reservation),)
    ).fetchone()
    assert status is not None and status["status"] == "RELEASED"


def test_circuit_open_primary_skips_to_fallback_without_leaking_reservation(
    tmp_path: Path,
) -> None:
    """When primary's circuit starts OPEN, it is not dispatched and its reservation is released."""
    from fastapi.responses import Response

    from llm_playground.api.base import ChatCompletionResult
    from llm_playground.helpers.circuit_breaker import ProviderCircuitBreaker
    from llm_playground.helpers.concurrency import ConcurrencyLimiter
    from llm_playground.helpers.fair_scheduler import (
        WeightedDeficitScheduler,
        WorkloadIsolationGuard,
    )
    from llm_playground.helpers.observability import ObservabilityManager
    from llm_playground.routers.completions import create_chat_completion
    from llm_playground.schemas.completions import ChatCompletionRequest, ChatMessage

    dao = SqliteDAO(Database(str(tmp_path / "cb_fallback.db")))
    settings = Settings(encryption_key="test-secret", key_hash_pepper="test-pepper")
    cipher = CredentialCipher(settings.encryption_key)
    conn_svc = ConnectionService(dao=dao, cipher=cipher, settings=settings)
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="test-pepper")
    cb = ProviderCircuitBreaker(failure_threshold=1, recovery_seconds=60.0)
    inf_svc = InferenceService(
        dao=dao, connection_service=conn_svc, settings=settings, circuit_breaker=cb
    )

    now = datetime.now(UTC)
    primary_id = uuid4()
    backup_id = uuid4()
    for cid, name, latency in ((primary_id, "Primary", 10), (backup_id, "Backup", 100)):
        dao.add_connection(
            ConnectionRecord(
                id=cid,
                tenant_id="default",
                provider_code="openai",
                connection_name=name,
                base_url="https://api.openai.com/v1",
                encrypted_api_key=cipher.encrypt("sk-test"),
                masked_api_key="sk-...test",
                additional_config={},
                connection_status="connected",
                last_verified_at=now,
                created_at=now,
                updated_at=now,
            )
        )
        dao.upsert_models(
            dao.get_connection(cid, tenant_id="default"),  # type: ignore[arg-type]
            [DiscoveredModel(model_id="gpt-4o-mini", display_name="GPT-4o Mini")],
        )
        dao.update_model_access_status(
            cid, "gpt-4o-mini", "VERIFIED", latency_ms=latency, tenant_id="default"
        )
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
                latency_ms=latency,
            )
        )

    # Trip primary circuit right after route resolution so Primary is ranked first
    # with an active reservation, then skipped by _guard_circuit at dispatch time.
    orig_resolve = inf_svc.resolve_route_decision

    def _resolve_then_trip(*args, **kwargs):  # type: ignore[no-untyped-def]
        decision = orig_resolve(*args, **kwargs)
        cb.record_failure(f"default:{primary_id}")
        assert cb.get_state(f"default:{primary_id}") == "OPEN"
        return decision

    inf_svc.resolve_route_decision = _resolve_then_trip  # type: ignore[method-assign]

    calls: dict[str, int] = {"Primary": 0, "Backup": 0}

    class _Adapter:
        def __init__(self, label: str) -> None:
            self._label = label

        async def chat_completion(self, *, model, messages, temperature=0.7, max_tokens=None):  # type: ignore[no-untyped-def]
            calls[self._label] += 1
            return ChatCompletionResult(
                id="cmpl-cb-fb",
                model=model,
                content="fallback ok",
                finish_reason="stop",
                prompt_tokens=4,
                completion_tokens=2,
                total_tokens=6,
            )

    conn_svc.get_adapter_for_record = lambda rec: _Adapter(rec.connection_name)  # type: ignore[method-assign, return-value]

    created = gov.create_key(
        VirtualKeyCreateRequest(name="cb-fb-key", max_cost_usd=10.0, max_tokens_budget=1000)
    )
    resp = Response()
    result = asyncio.run(
        create_chat_completion(
            payload=ChatCompletionRequest(
                model="auto",
                messages=[ChatMessage(role="user", content="hello fallback")],
                max_tokens=16,
                use_cache=False,
            ),
            response=resp,
            service=inf_svc,
            governance=gov,
            concurrency=ConcurrencyLimiter(global_limit=10),
            fair_scheduler=WeightedDeficitScheduler(max_concurrent=10, max_queue_per_tenant=10),
            workload_guard=WorkloadIsolationGuard({"chat": 10}),
            obs=ObservabilityManager(settings),
            authorization=f"Bearer {created.api_key}",
            x_user_id=None,
        )
    )

    assert result.choices[0].message.content == "fallback ok"
    assert calls["Primary"] == 0
    assert calls["Backup"] == 1

    key = dao.get_virtual_key(created.id, tenant_id="default")
    assert key is not None
    assert key.tokens_used == 6
    assert key.cost_used_micro_usd > 0
    assert key.reserved_tokens == 0
    assert key.reserved_cost_micro_usd == 0

    rows = dao._db.conn.execute(
        "SELECT request_id, status FROM usage_reservations "
        "WHERE virtual_key_id = ? ORDER BY created_at",
        (str(created.id),),
    ).fetchall()
    statuses = [r["status"] for r in rows]
    assert statuses == ["RELEASED", "SETTLED"]


def test_redis_release_error_does_not_mask_request_cancellation() -> None:
    """A Redis outage during lease cleanup must preserve the original cancellation."""
    import redis

    from llm_playground.helpers.redis_state import RedisConcurrencyLimiter

    class _RedisWithFailedRelease:
        registered = 0

        def register_script(self, _script):  # type: ignore[no-untyped-def]
            self.registered += 1
            if self.registered == 1:
                return lambda **_kwargs: [1, 0]
            if self.registered == 2:

                def _release(**_kwargs):  # type: ignore[no-untyped-def]
                    raise redis.ConnectionError("simulated Redis outage")

                return _release
            return lambda **_kwargs: 1

    limiter = RedisConcurrencyLimiter(
        _RedisWithFailedRelease(),  # type: ignore[arg-type]
        global_limit=1,
        lease_ms=60_000,
    )

    async def _run() -> None:
        with pytest.raises(asyncio.CancelledError):
            async with limiter.acquire(key="cancelled-request", key_limit=1):
                raise asyncio.CancelledError

    asyncio.run(_run())
