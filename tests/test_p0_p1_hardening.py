from collections.abc import AsyncIterator, Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from llm_playground.api.base import (
    BaseLLMProvider,
    ChatCompletionResult,
    DiscoveredModel,
    ProviderError,
)
from llm_playground.config import Settings
from llm_playground.dao.base import ConnectionRecord
from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database
from llm_playground.helpers.circuit_breaker import ProviderCircuitBreaker
from llm_playground.helpers.concurrency import ConcurrencyLimiter
from llm_playground.helpers.pricing import PRICE_VERSION, calculate_cost_micro_usd
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.response_cache import TTLCache
from llm_playground.helpers.security import CredentialCipher, SecurityError, validate_base_url
from llm_playground.main import app
from llm_playground.routers.deps import (
    get_concurrency_limiter,
    get_dao,
    get_governance_service,
    get_inference_service,
)
from llm_playground.services.connection_service import ConnectionService
from llm_playground.services.governance_service import GovernanceService, _redact_audit_dict
from llm_playground.services.inference_service import InferenceService


class _FlakyOrStreamAdapter(BaseLLMProvider):
    def __init__(self, *, fail_503: bool = False) -> None:
        self.fail_503 = fail_503
        self.calls = 0

    async def validate_connection(self) -> tuple[bool, str]:
        return True, "ok"

    async def list_models(self) -> list[DiscoveredModel]:
        return []

    async def verify_model(self, model_id: str) -> tuple[str, str | None]:
        return "VERIFIED", None

    async def chat_completion(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        temperature: float = 0.7,
        max_tokens: int | None = None,
    ) -> ChatCompletionResult:
        self.calls += 1
        if self.fail_503:
            raise ProviderError("Upstream 503", status_code=503, code="UPSTREAM_UNAVAILABLE")
        return ChatCompletionResult(
            id="chatcmpl-p0",
            model=model,
            content="ok",
            prompt_tokens=5,
            completion_tokens=5,
            total_tokens=10,
        )

    async def stream_completion(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        temperature: float = 0.7,
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]:
        yield "Hello "
        yield "streamed"


@pytest.fixture
def hardened_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[
    tuple[TestClient, SqliteDAO, GovernanceService, _FlakyOrStreamAdapter, ProviderCircuitBreaker],
    None,
    None,
]:
    db = Database(str(tmp_path / "hardened.db"))
    dao = SqliteDAO(db)
    cipher = CredentialCipher("test-secret")
    limiter = TokenBucketLimiter()
    cache = TTLCache(default_ttl_seconds=60.0)
    cb = ProviderCircuitBreaker(failure_threshold=2, recovery_seconds=30.0)
    conc = ConcurrencyLimiter(global_limit=100)
    settings = Settings(openai_api_key="sk-real", key_hash_pepper="pepper")
    conn_service = ConnectionService(dao=dao, cipher=cipher, settings=settings)
    inf_service = InferenceService(
        dao=dao,
        connection_service=conn_service,
        settings=settings,
        cache=cache,
        circuit_breaker=cb,
    )
    gov_service = GovernanceService(dao=dao, limiter=limiter, key_pepper="pepper")
    adapter = _FlakyOrStreamAdapter()

    monkeypatch.setattr(
        "llm_playground.services.inference_service.create_provider_adapter",
        lambda **kwargs: adapter,
    )

    app.dependency_overrides[get_dao] = lambda: dao
    app.dependency_overrides[get_governance_service] = lambda: gov_service
    app.dependency_overrides[get_inference_service] = lambda: inf_service
    app.dependency_overrides[get_concurrency_limiter] = lambda: conc
    try:
        yield TestClient(app), dao, gov_service, adapter, cb
    finally:
        app.dependency_overrides.clear()
        db.close()


def test_post_route_allowlist_tpm_and_embeddings_limits(
    hardened_client: tuple[
        TestClient, SqliteDAO, GovernanceService, _FlakyOrStreamAdapter, ProviderCircuitBreaker
    ],
) -> None:
    client, _, gov_service, _, _ = hardened_client
    resp = client.post(
        "/api/v1/keys",
        json={
            "name": "Bounded Key",
            "allowed_models": ["gpt-4o-mini"],
            "tpm_limit": 50,
            "max_input_tokens": 30,
            "max_output_tokens": 20,
        },
    )
    assert resp.status_code == 201
    raw_key = resp.json()["api_key"]
    key_rec = gov_service.authenticate_key(raw_key)

    # Even if router tries to pick a forbidden model, post-route check returns 403
    with pytest.raises(Exception) as exc_403:
        gov_service.authorize_resolved_request(
            record=key_rec,
            resolved_model="claude-opus-4",
            user_id="alice",
            input_tokens=5,
        )
    assert "403" in str(exc_403.value)

    # max_input_tokens enforced -> 400
    long_prompt = " ".join(f"tok{i}" for i in range(40))
    r_input = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": long_prompt}]},
    )
    assert r_input.status_code == 400

    # Embeddings batch > 128 items rejected -> 400
    r_emb = client.post(
        "/v1/embeddings",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={"model": "gpt-4o-mini", "input": ["x"] * 129},
    )
    assert r_emb.status_code == 400


def test_streaming_settles_usage_and_circuit_breaker_opens(
    hardened_client: tuple[
        TestClient, SqliteDAO, GovernanceService, _FlakyOrStreamAdapter, ProviderCircuitBreaker
    ],
) -> None:
    client, dao, _, adapter, cb = hardened_client
    resp = client.post("/api/v1/keys", json={"name": "Stream Key", "max_cost_usd": 1.0})
    raw_key = resp.json()["api_key"]
    key_id = resp.json()["id"]

    # Streaming settles usage in finally and clears reserved_cost_usd
    stream_resp = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={
            "model": "gpt-4o-mini",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": True,
        },
    )
    assert stream_resp.status_code == 200
    assert "Hello " in stream_resp.text
    usage = client.get(f"/api/v1/keys/{key_id}/usage").json()
    assert usage["total_requests"] == 1
    assert usage["tokens_used"] > 0

    # Circuit breaker opens after 2 consecutive 503s and short-circuits 3rd call
    # First warm cache at temp=0 so we also verify cache HITs bypass OPEN circuits
    warm = client.post(
        "/v1/chat/completions",
        json={
            "model": "gpt-4o-mini",
            "messages": [{"role": "user", "content": "cached-before-outage"}],
            "temperature": 0.0,
        },
    )
    assert warm.status_code == 200

    adapter.fail_503 = True
    for _ in range(2):
        r = client.post(
            "/v1/chat/completions",
            json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert r.status_code == 503
    # Circuit is per provider (here the .env bootstrap provider), not per model
    assert cb.get_state("default:env:openai") == "OPEN"
    calls_before = adapter.calls
    r_open = client.post(
        "/v1/chat/completions",
        json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert r_open.status_code == 503
    assert adapter.calls == calls_before

    # Cached response is STILL served even while circuit is OPEN
    r_cached = client.post(
        "/v1/chat/completions",
        json={
            "model": "gpt-4o-mini",
            "messages": [{"role": "user", "content": "cached-before-outage"}],
            "temperature": 0.0,
        },
    )
    assert r_cached.status_code == 200
    assert r_cached.headers["X-Cache"] == "HIT"


def test_stale_reservation_recovery(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "stale.db"))
    dao = SqliteDAO(db)
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="p")
    created = gov.create_key(
        __import__(
            "llm_playground.schemas.keys", fromlist=["VirtualKeyCreateRequest"]
        ).VirtualKeyCreateRequest(name="Stale Key", max_cost_usd=1.0)
    )
    res_id = dao.reserve_budget(created.id, 500_000, ttl_seconds=-1)
    assert res_id is not None

    # Force expires_at in the past and run recovery
    past = (datetime.now(UTC) - timedelta(seconds=10)).isoformat()
    with db.lock:
        db.conn.execute(
            "UPDATE usage_reservations SET expires_at = ? WHERE id = ?",
            (past, str(res_id)),
        )
        db.conn.commit()

    expired_count = dao.expire_stale_reservations()
    assert expired_count == 1
    loaded = dao.get_virtual_key(created.id)
    assert loaded is not None
    assert loaded.reserved_cost_micro_usd == 0
    db.close()


def test_token_budget_reservation_prevents_token_race(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "tok_race.db"))
    dao = SqliteDAO(db)
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="p")
    created = gov.create_key(
        __import__(
            "llm_playground.schemas.keys", fromlist=["VirtualKeyCreateRequest"]
        ).VirtualKeyCreateRequest(name="Token Race Key", max_tokens_budget=100)
    )
    key_rec = gov.authenticate_key(created.api_key)

    # First concurrent request reserves 60 tokens -> succeeds
    res1, _, tok1 = gov.authorize_resolved_request(
        record=key_rec,
        resolved_model="gpt-4o-mini",
        user_id="alice",
        input_tokens=40,
        max_output_tokens=20,
    )
    assert res1 is not None
    assert tok1 == 60

    # Soft budget: 40 tokens of headroom remain, so a second request is admitted even
    # though its 50-token estimate overruns; it will finish and settle real usage.
    res2, _, _ = gov.authorize_resolved_request(
        record=key_rec,
        resolved_model="gpt-4o-mini",
        user_id="bob",
        input_tokens=30,
        max_output_tokens=20,
    )
    assert res2 is not None

    # Headroom is now fully committed (60 + 50 >= 100): a third request is refused atomically
    with pytest.raises(Exception) as exc_429:
        gov.authorize_resolved_request(
            record=key_rec,
            resolved_model="gpt-4o-mini",
            user_id="carol",
            input_tokens=1,
            max_output_tokens=1,
        )
    assert "429" in str(exc_429.value)
    db.close()


def test_tenant_scoped_connection_isolation_body_limit_and_audit_redaction(
    hardened_client: tuple[
        TestClient, SqliteDAO, GovernanceService, _FlakyOrStreamAdapter, ProviderCircuitBreaker
    ],
) -> None:
    client, dao, _, _, _ = hardened_client
    now = datetime.now(UTC)
    dao.create_tenant(
        __import__("llm_playground.dao.base", fromlist=["TenantRecord"]).TenantRecord(
            id="tenant-b", name="Tenant B", is_active=True, created_at=now
        )
    )
    conn_b_id = uuid4()
    dao.add_connection(
        ConnectionRecord(
            id=conn_b_id,
            tenant_id="tenant-b",
            provider_code="openai",
            connection_name="Tenant B OpenAI",
            base_url="https://api.openai.com/v1",
            encrypted_api_key="enc",
            masked_api_key="sk-****1234",
            additional_config={},
            connection_status="connected",
            last_verified_at=now,
            created_at=now,
            updated_at=now,
        )
    )
    # Default tenant key cannot target tenant-b's connection_id -> 404
    k_default = client.post("/api/v1/keys", json={"name": "Default Key"}).json()
    cross_tenant = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {k_default['api_key']}"},
        json={
            "model": "gpt-4o-mini",
            "connection_id": str(conn_b_id),
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert cross_tenant.status_code == 404

    # Oversized raw Content-Length rejected with 413 before JSON parsing
    too_large = client.post(
        "/v1/chat/completions",
        headers={"Content-Length": str(5 * 1024 * 1024)},
        content=b"{}",
    )
    assert too_large.status_code == 413

    # Audit secret redaction (recursive + avoids false positives like 'monkey')
    redacted = _redact_audit_dict(
        {
            "api_key": "sk-123",
            "openai_key": "sk-456",
            "monkey": "banana",
            "nested": {"access_token": "tok-xyz", "safe": 1},
        }
    )
    assert redacted == {
        "api_key": "[REDACTED]",
        "openai_key": "[REDACTED]",
        "monkey": "banana",
        "nested": {"access_token": "[REDACTED]", "safe": 1},
    }
    assert (
        calculate_cost_micro_usd(model_id="gpt-4o", prompt_tokens=1000, completion_tokens=500) > 0
    )
    assert PRICE_VERSION == "2026-12-v1"

    # SSRF IPv4-mapped IPv6 and cloud metadata endpoints blocked
    for bad_url in (
        "https://[::ffff:127.0.0.1]/v1",
        "https://169.254.169.254/latest/meta-data",
        "https://metadata.google.internal/computeMetadata/v1",
    ):
        with pytest.raises(SecurityError):
            validate_base_url(bad_url, allow_private=False)


def test_per_user_concurrent_token_reservation(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "user_tok_race.db"))
    dao = SqliteDAO(db)
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="p")
    created = gov.create_key(
        __import__(
            "llm_playground.schemas.keys", fromlist=["VirtualKeyCreateRequest"]
        ).VirtualKeyCreateRequest(name="Per-User Cap Key", per_user_token_budget=100)
    )
    key_rec = gov.authenticate_key(created.api_key)

    res1 = dao.reserve_budget(key_rec.id, 0, reserve_tokens=60, user_id="alice")
    assert res1 is not None
    # Soft budget: alice still has 40 tokens of headroom, so a 50-token request is admitted
    res2 = dao.reserve_budget(key_rec.id, 0, reserve_tokens=50, user_id="alice")
    assert res2 is not None
    # Her headroom is now fully committed (60 + 50 >= 100), so the next one is refused
    res3 = dao.reserve_budget(key_rec.id, 0, reserve_tokens=1, user_id="alice")
    assert res3 is None
    # Different user bob has independent 100-token budget
    res_bob = dao.reserve_budget(key_rec.id, 0, reserve_tokens=80, user_id="bob")
    assert res_bob is not None
    db.close()


def test_concurrent_sqlite_reservations_never_overspend(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "concurrent.db"))
    dao = SqliteDAO(db)
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="p")
    created = gov.create_key(
        __import__(
            "llm_playground.schemas.keys", fromlist=["VirtualKeyCreateRequest"]
        ).VirtualKeyCreateRequest(
            name="Concurrency Stress Key",
            max_cost_usd=0.005,
            max_tokens_budget=250,
        )
    )

    def _attempt(i: int) -> bool:
        return (
            dao.reserve_budget(
                created.id,
                1000,
                reserve_tokens=50,
                user_id=f"user-{i}",
            )
            is not None
        )

    with ThreadPoolExecutor(max_workers=16) as pool:
        outcomes = list(pool.map(_attempt, range(20)))

    # Budget allows exactly 5 reservations (5 * 1000 = 5000 micro-USD, 5 * 50 = 250 tokens)
    assert sum(1 for ok in outcomes if ok) == 5
    loaded = dao.get_virtual_key(created.id)
    assert loaded is not None
    assert loaded.reserved_cost_micro_usd == 5000
    assert loaded.reserved_tokens == 250
    db.close()


def test_composite_tenant_project_fk_blocks_cross_tenant_binding(tmp_path: Path) -> None:
    import sqlite3

    db = Database(str(tmp_path / "fk_test.db"))
    dao = SqliteDAO(db)
    now = datetime.now(UTC)
    dao.create_tenant(
        __import__("llm_playground.dao.base", fromlist=["TenantRecord"]).TenantRecord(
            id="tenant-b", name="Tenant B", is_active=True, created_at=now
        )
    )
    dao.create_project(
        __import__("llm_playground.dao.base", fromlist=["ProjectRecord"]).ProjectRecord(
            id="proj-b", tenant_id="tenant-b", name="Proj B", is_active=True, created_at=now
        )
    )
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="p")
    with pytest.raises(sqlite3.IntegrityError):
        gov.create_key(
            __import__(
                "llm_playground.schemas.keys", fromlist=["VirtualKeyCreateRequest"]
            ).VirtualKeyCreateRequest(
                name="Cross-Tenant Bad Key",
                tenant_id="default",
                project_id="proj-b",
            )
        )
    db.close()


def test_p1_single_immutable_route_decision_across_sync_stream_and_embeddings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import FrozenInstanceError
    from uuid import uuid4

    from llm_playground.api.base import (
        BaseLLMProvider,
        ChatCompletionResult,
        DiscoveredModel,
        EmbeddingResult,
    )
    from llm_playground.dao.base import ConnectionRecord, InMemoryDAO
    from llm_playground.helpers.response_cache import TTLCache
    from llm_playground.services.connection_service import ConnectionService
    from llm_playground.services.inference_service import InferenceService, RouteDecision

    class _FakeAdapter(BaseLLMProvider):
        async def validate_connection(self) -> tuple[bool, str]:
            return True, "ok"

        async def list_models(self) -> list[DiscoveredModel]:
            return []

        async def verify_model(self, model_id: str) -> tuple[str, str | None]:
            return "VERIFIED", None

        async def chat_completion(self, *, model, messages, temperature=0.7, max_tokens=None):  # type: ignore[no-untyped-def]
            return ChatCompletionResult(
                id="chat-1",
                model=model,
                content="ok",
                finish_reason="stop",
                prompt_tokens=5,
                completion_tokens=2,
                total_tokens=7,
            )

        async def stream_completion(self, *, model, messages, temperature=0.7, max_tokens=None):  # type: ignore[no-untyped-def]
            yield "ok"

        async def create_embeddings(self, *, model, inputs):  # type: ignore[no-untyped-def]
            return EmbeddingResult(
                model=model, embeddings=[[0.1, 0.2]], prompt_tokens=3, total_tokens=3
            )

    dao = InMemoryDAO()
    now = datetime.now(UTC)
    conn_id = uuid4()
    from llm_playground.helpers.security import CredentialCipher

    cipher = CredentialCipher("s")
    conn_rec = ConnectionRecord(
        id=conn_id,
        tenant_id="default",
        provider_code="openai",
        connection_name="Primary",
        base_url="https://api.openai.com/v1",
        encrypted_api_key=cipher.encrypt("sk-test"),
        masked_api_key="sk-...st",
        additional_config={},
        connection_status="connected",
        last_verified_at=now,
        created_at=now,
        updated_at=now,
    )
    dao.add_connection(conn_rec)
    dao.upsert_models(
        conn_rec,
        [
            DiscoveredModel(
                model_id="gpt-4o-mini",
                display_name="gpt-4o-mini",
                model_type="chat",
                context_window=128000,
                capabilities={"chat": True},
            )
        ],
    )
    dao.update_model_access_status(
        conn_id,
        "gpt-4o-mini",
        "VERIFIED",
        latency_ms=10,
    )
    dao.upsert_models(
        conn_rec,
        [
            DiscoveredModel(
                model_id="text-embedding-3-small",
                display_name="text-embedding-3-small",
                model_type="embedding",
                capabilities={"embeddings": True},
            )
        ],
    )
    dao.update_model_access_status(conn_id, "text-embedding-3-small", "VERIFIED", latency_ms=10)
    from llm_playground.dao.base import CapabilityVerificationRecord

    dao.upsert_capability_verification(
        CapabilityVerificationRecord(
            id=uuid4(),
            connection_id=conn_id,
            connection_version=conn_rec.connection_version,
            model_id="text-embedding-3-small",
            capability="embeddings",
            status="VERIFIED",
            verified_at=now,
            expires_at=None,
        )
    )

    settings = __import__("llm_playground.config", fromlist=["Settings"]).Settings(_env_file=None)
    conn_svc = ConnectionService(dao=dao, cipher=cipher, settings=settings)
    monkeypatch.setattr(conn_svc, "get_adapter_for_record", lambda rec: _FakeAdapter())
    cache = TTLCache()
    inf = InferenceService(dao=dao, connection_service=conn_svc, settings=settings, cache=cache)

    select_calls = 0
    orig_select = inf._select_connection

    def _counting_select(**kwargs):  # type: ignore[no-untyped-def]
        nonlocal select_calls
        select_calls += 1
        return orig_select(**kwargs)

    monkeypatch.setattr(inf, "_select_connection", _counting_select)

    decision = inf.resolve_route_decision(
        requested_model="auto",
        messages=[{"role": "user", "content": "hi"}],
        tenant_id="default",
    )
    assert isinstance(decision, RouteDecision)
    assert decision.connection_id == conn_id
    assert decision.provider_code == "openai"
    assert decision.circuit_key == f"default:{conn_id}"
    assert decision.source == "saved_connection"
    assert select_calls == 0

    with pytest.raises(FrozenInstanceError):
        decision.model = "other"  # type: ignore[misc]

    # Cache lookup + execution + streaming reuse `decision` without re-calling `_select_connection`
    import asyncio

    from llm_playground.schemas.completions import (
        ChatCompletionRequest,
        ChatMessage,
        EmbeddingRequest,
    )

    req = ChatCompletionRequest(
        model="auto",
        messages=[ChatMessage(role="user", content="hi")],
        temperature=0.0,
    )
    cached, cache_key = inf.lookup_cached_completion(
        req,
        target_model=decision.model,
        tenant_id="default",
        project_id="default",
        messages=[{"role": "user", "content": "hi"}],
        max_tokens=100,
        decision=decision,
    )
    assert cached is None
    assert cache_key

    resp, prov = asyncio.run(
        inf.execute_chat_completion(
            req,
            target_model=decision.model,
            cache_key=cache_key,
            tenant_id="default",
            allowed_providers=None,
            messages=[{"role": "user", "content": "hi"}],
            max_tokens=100,
            decision=decision,
        )
    )
    assert prov == "openai"
    assert resp.model == "gpt-4o-mini"
    assert select_calls == 0

    # Cache hit uses the resolved connection_id even when payload.connection_id is None
    cached_hit, _ = inf.lookup_cached_completion(
        req,
        target_model=decision.model,
        tenant_id="default",
        project_id="default",
        messages=[{"role": "user", "content": "hi"}],
        max_tokens=100,
        decision=decision,
    )
    assert cached_hit is not None

    async def _run_stream() -> list[str]:
        p_code, events = await inf.open_stream(
            req,
            target_model=decision.model,
            tenant_id="default",
            allowed_providers=None,
            messages=[{"role": "user", "content": "hi"}],
            max_tokens=100,
            decision=decision,
        )
        assert p_code == "openai"
        return [chunk async for chunk in events]

    chunks = asyncio.run(_run_stream())
    assert any("[DONE]" in c for c in chunks)
    assert select_calls == 0

    emb_decision = inf.resolve_embedding_decision(
        requested_model="text-embedding-3-small",
        tenant_id="default",
    )
    assert select_calls == 1
    emb_resp, emb_prov = asyncio.run(
        inf.create_embeddings(
            EmbeddingRequest(model="text-embedding-3-small", input="hello"),
            tenant_id="default",
            allowed_providers=None,
            decision=emb_decision,
        )
    )
    assert emb_prov == "openai"
    assert emb_resp.usage.total_tokens == 3
    assert select_calls == 1


def test_p1_verification_invalidated_on_credential_change_and_ttl_expiry(tmp_path: Path) -> None:
    from datetime import timedelta
    from uuid import uuid4

    from fastapi import HTTPException

    from llm_playground.api.base import DiscoveredModel
    from llm_playground.config import Settings
    from llm_playground.dao.base import ConnectionRecord
    from llm_playground.helpers.security import CredentialCipher
    from llm_playground.schemas.connections import ConnectionUpdateRequest
    from llm_playground.services.connection_service import ConnectionService
    from llm_playground.services.inference_service import InferenceService

    db = Database(str(tmp_path / "p1_ttl.db"))
    dao = SqliteDAO(db)
    cipher = CredentialCipher("s")
    settings = Settings(_env_file=None, model_verification_ttl_seconds=60)
    conn_svc = ConnectionService(dao=dao, cipher=cipher, settings=settings)
    inf = InferenceService(dao=dao, connection_service=conn_svc, settings=settings)

    now = datetime.now(UTC)
    conn_id = uuid4()
    conn_rec = ConnectionRecord(
        id=conn_id,
        tenant_id="default",
        provider_code="openai",
        connection_name="Primary",
        base_url="https://api.openai.com/v1",
        encrypted_api_key=cipher.encrypt("sk-1"),
        masked_api_key="sk-...1",
        additional_config={},
        connection_status="connected",
        last_verified_at=now,
        created_at=now,
        updated_at=now,
    )
    dao.add_connection(conn_rec)
    dao.upsert_models(
        conn_rec,
        [
            DiscoveredModel(
                model_id="gpt-4o-mini",
                display_name="gpt-4o-mini",
                model_type="chat",
                capabilities={"chat": True},
            )
        ],
    )
    assert dao.update_model_access_status(conn_id, "gpt-4o-mini", "VERIFIED", latency_ms=15)

    # Freshly verified model is eligible
    decision = inf.resolve_route_decision(
        requested_model="auto",
        messages=[{"role": "user", "content": "hi"}],
        tenant_id="default",
    )
    assert decision.model == "gpt-4o-mini"

    # Expired verification is rejected with 503
    expired_ts = (datetime.now(UTC) - timedelta(seconds=120)).isoformat()
    with db.lock:
        db.conn.execute(
            "UPDATE llm_models SET last_tested_at = ? WHERE connection_id = ?",
            (expired_ts, str(conn_id)),
        )
        db.conn.commit()
    with pytest.raises(HTTPException) as exc_info:
        inf.resolve_route_decision(
            requested_model="auto",
            messages=[{"role": "user", "content": "hi"}],
            tenant_id="default",
        )
    assert exc_info.value.status_code == 503

    # Re-verify, then rotate API key via ConnectionService -> models reset to DISCOVERED
    assert dao.update_model_access_status(conn_id, "gpt-4o-mini", "VERIFIED", latency_ms=10)
    updated = conn_svc.update_connection(
        conn_id, ConnectionUpdateRequest(api_key="sk-2"), tenant_id="default"
    )
    assert updated.connection_status == "unverified"
    models = dao.list_models(connection_id=conn_id)
    assert len(models) == 1
    assert models[0].access_status == "DISCOVERED"
    assert models[0].last_tested_at is None
    db.close()


def test_p2_unknown_pricing_fails_closed_for_usd_budget_and_uncertain_timeout(
    tmp_path: Path,
) -> None:
    from fastapi import HTTPException

    from llm_playground.helpers.pricing import has_known_pricing
    from llm_playground.schemas.keys import VirtualKeyCreateRequest

    assert has_known_pricing("gpt-4o-mini") is True
    assert has_known_pricing("custom/unknown-model-x") is False

    db = Database(str(tmp_path / "p2_accounting.db"))
    dao = SqliteDAO(db)
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="p")

    usd_key = gov.create_key(VirtualKeyCreateRequest(name="USD Key", max_cost_usd=1.0))
    usd_rec = gov.authenticate_key(usd_key.api_key)

    with pytest.raises(HTTPException) as exc_info:
        gov.authorize_resolved_request(
            record=usd_rec,
            resolved_model="custom/unknown-model-x",
            user_id="alice",
            input_tokens=10,
            max_output_tokens=100,
        )
    assert exc_info.value.status_code == 422

    # Known model reserves cleanly, and timeout transitions reservation to UNCERTAIN (held)
    res_id, res_micro, _ = gov.authorize_resolved_request(
        record=usd_rec,
        resolved_model="gpt-4o-mini",
        user_id="alice",
        input_tokens=100,
        max_output_tokens=200,
    )
    assert res_id is not None
    assert res_micro > 0
    assert gov.mark_reservation_uncertain(res_id) is True

    row = db.conn.execute(
        "SELECT status FROM usage_reservations WHERE id = ?", (str(res_id),)
    ).fetchone()
    assert row is not None
    assert row["status"] == "UNCERTAIN"
    held_key = dao.get_virtual_key(usd_rec.id)
    assert held_key is not None
    assert held_key.reserved_cost_micro_usd == res_micro

    # Once expired, stale reconciler conservatively settles UNCERTAIN for hard-budget keys
    with db.lock:
        db.conn.execute(
            "UPDATE usage_reservations SET expires_at = '2000-01-01T00:00:00+00:00' WHERE id = ?",
            (str(res_id),),
        )
        db.conn.commit()
    assert dao.expire_stale_reservations() == 1
    row_after = db.conn.execute(
        "SELECT status FROM usage_reservations WHERE id = ?", (str(res_id),)
    ).fetchone()
    assert row_after is not None
    assert row_after["status"] == "SETTLED_UNCERTAIN"
    settled_key = dao.get_virtual_key(usd_rec.id)
    assert settled_key is not None
    assert settled_key.reserved_cost_micro_usd == 0
    assert settled_key.cost_used_micro_usd == res_micro
    db.close()


def test_p0_effective_policy_in_flight_and_token_only_uncertain_settlement(
    tmp_path: Path,
) -> None:
    from llm_playground.governance import resolve_effective_policy
    from llm_playground.schemas.keys import VirtualKeyCreateRequest

    db = Database(str(tmp_path / "p0_token_uncertain.db"))
    dao = SqliteDAO(db)
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="p")

    tok_key = gov.create_key(
        VirtualKeyCreateRequest(
            name="Token-Only Key",
            max_tokens_budget=1000,
            per_user_token_budget=500,
            prompt_policy="concise",
        )
    )
    tok_rec = gov.authenticate_key(tok_key.api_key)

    # Caller requesting routing_profile="raw" + prompt_policy="raw" cannot weaken key's concise
    eff = resolve_effective_policy(
        key_record=tok_rec,
        requested_prompt_policy="raw",
        requested_routing_profile="raw",
    )
    assert eff.prompt_policy == "concise"
    assert eff.rewrite_enabled is True

    # Reserve token-only budget -> PENDING -> IN_FLIGHT
    res_id, _, res_tokens = gov.authorize_resolved_request(
        record=tok_rec,
        resolved_model="gpt-4o-mini",
        user_id="alice",
        input_tokens=50,
        max_output_tokens=100,
    )
    assert res_id is not None
    assert res_tokens == 150
    assert gov.mark_reservation_in_flight(res_id) is True

    # Simulate worker crash while IN_FLIGHT -> expire_stale_reservations settles conservatively
    with db.lock:
        db.conn.execute(
            "UPDATE usage_reservations SET expires_at = '2000-01-01T00:00:00+00:00' WHERE id = ?",
            (str(res_id),),
        )
        db.conn.commit()
    assert dao.expire_stale_reservations() == 1
    assert dao.expire_stale_reservations() == 0  # idempotent: never settles twice

    loaded = dao.get_virtual_key(tok_rec.id)
    assert loaded is not None
    assert loaded.tokens_used == 150
    assert loaded.reserved_tokens == 0
    assert dao.get_user_tokens_used(tok_rec.id, "alice") == 150
    db.close()


def test_p0_cas_in_flight_race_billing_outcome_and_policy_hierarchy(tmp_path: Path) -> None:
    from llm_playground.api.base import BillingOutcome, ProviderError
    from llm_playground.governance import PolicyScope, resolve_effective_policy
    from llm_playground.schemas.keys import VirtualKeyCreateRequest

    # 1. BillingOutcome defaults to UNKNOWN unless explicitly confirmed not billed
    assert ProviderError("bad key", status_code=401).billing_outcome == BillingOutcome.UNKNOWN
    assert (
        ProviderError(
            "bad req", status_code=400, billing_outcome=BillingOutcome.CONFIRMED_NOT_BILLED
        ).billing_outcome
        == BillingOutcome.CONFIRMED_NOT_BILLED
    )
    assert ProviderError("err", status_code=500).billing_outcome == BillingOutcome.UNKNOWN
    assert ProviderError("down", status_code=503).billing_outcome == BillingOutcome.UNKNOWN

    # 2. CAS IN_FLIGHT rejects expired reservation and succeeds only once
    db = Database(str(tmp_path / "p0_cas.db"))
    dao = SqliteDAO(db)
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="p")
    key = gov.create_key(VirtualKeyCreateRequest(name="CAS Key", max_cost_usd=1.0))
    rec = gov.authenticate_key(key.api_key)

    res_expired = dao.reserve_budget(
        rec.id, 1000, reserve_tokens=10, user_id="u1", request_id="exec_1:att:1", ttl_seconds=-1
    )
    assert res_expired is not None
    assert dao.mark_reservation_in_flight(res_expired) is False

    res_live = dao.reserve_budget(
        rec.id, 1000, reserve_tokens=10, user_id="u1", request_id="exec_1:att:2", ttl_seconds=60
    )
    assert res_live is not None
    assert dao.mark_reservation_in_flight(res_live) is True
    assert dao.mark_reservation_in_flight(res_live) is False  # CAS: already IN_FLIGHT

    # 3. Multi-tier EffectivePolicy intersection
    eff = resolve_effective_policy(
        key_record=rec,
        requested_prompt_policy="raw",
        requested_routing_profile="auto",
        platform_policy=PolicyScope(
            allowed_providers=("openai", "anthropic"),
            max_output_tokens=2048,
            allow_caching=True,
        ),
        tenant_policy=PolicyScope(
            allowed_providers=("openai", "groq"),
            allowed_routing_profiles=("auto", "private"),
            force_prompt_policy="concise",
            allow_caching=False,
        ),
        project_policy=PolicyScope(max_output_tokens=1024),
    )
    assert eff.allowed_providers == ("openai",)
    assert eff.max_output_tokens == 1024
    assert eff.prompt_policy == "concise"
    assert eff.rewrite_enabled is True
    assert eff.routing_profile == "auto"
    assert eff.allow_caching is False

    # Disjoint allowlists intersect to empty tuple (), never None (unrestricted)
    with pytest.raises(HTTPException) as denied:
        resolve_effective_policy(
            key_record=rec,
            platform_policy=PolicyScope(allowed_providers=("openai",)),
            tenant_policy=PolicyScope(allowed_providers=("anthropic",)),
        )
    assert denied.value.status_code == 403
    with pytest.raises(HTTPException) as denied_profile:
        resolve_effective_policy(
            key_record=rec,
            requested_routing_profile="quality",
            tenant_policy=PolicyScope(allowed_routing_profiles=("auto",)),
        )
    assert denied_profile.value.status_code == 403
    db.close()
