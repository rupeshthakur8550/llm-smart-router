from collections.abc import AsyncIterator, Generator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from llm_playground.api.base import (
    BaseLLMProvider,
    ChatCompletionResult,
    DiscoveredModel,
)
from llm_playground.config import Settings
from llm_playground.dao.base import ConnectionRecord
from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.response_cache import TTLCache
from llm_playground.helpers.security import CredentialCipher
from llm_playground.main import app
from llm_playground.routers.deps import (
    get_dao,
    get_governance_service,
    get_inference_service,
)
from llm_playground.services.connection_service import ConnectionService
from llm_playground.services.governance_service import GovernanceService
from llm_playground.services.inference_service import InferenceService


class _TenantSpyAdapter(BaseLLMProvider):
    def __init__(self) -> None:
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
        return ChatCompletionResult(
            id=f"chatcmpl-{self.calls}",
            model=model,
            content=f"reply-{self.calls}",
            prompt_tokens=10,
            completion_tokens=10,
            total_tokens=20,
        )

    async def stream_completion(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        temperature: float = 0.7,
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]:
        yield "ok"


@pytest.fixture
def control_plane_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[tuple[TestClient, SqliteDAO, GovernanceService, _TenantSpyAdapter], None, None]:
    db = Database(str(tmp_path / "control_plane.db"))
    dao = SqliteDAO(db)
    cipher = CredentialCipher("test-secret")
    limiter = TokenBucketLimiter()
    cache = TTLCache(default_ttl_seconds=60.0)
    settings = Settings(
        openai_api_key="sk-real-secret",
        key_hash_pepper="super-secret-pepper",
    )
    conn_service = ConnectionService(dao=dao, cipher=cipher, settings=settings)
    inf_service = InferenceService(
        dao=dao,
        connection_service=conn_service,
        settings=settings,
        cache=cache,
    )
    gov_service = GovernanceService(
        dao=dao,
        limiter=limiter,
        key_pepper=settings.key_hash_pepper,
    )
    adapter = _TenantSpyAdapter()

    monkeypatch.setattr(
        "llm_playground.services.inference_service.create_provider_adapter",
        lambda **kwargs: adapter,
    )

    app.dependency_overrides[get_dao] = lambda: dao
    app.dependency_overrides[get_governance_service] = lambda: gov_service
    app.dependency_overrides[get_inference_service] = lambda: inf_service
    try:
        yield TestClient(app), dao, gov_service, adapter
    finally:
        app.dependency_overrides.clear()
        db.close()


def test_cross_tenant_connection_rejected_before_upstream(
    control_plane_client: tuple[TestClient, SqliteDAO, GovernanceService, _TenantSpyAdapter],
) -> None:
    client, dao, _, adapter = control_plane_client
    assert client.post("/api/v1/tenants", json={"id": "acme", "name": "Acme"}).status_code == 201
    assert (
        client.post("/api/v1/tenants", json={"id": "globex", "name": "Globex"}).status_code == 201
    )
    assert (
        client.post("/api/v1/tenants/acme/projects", json={"id": "app", "name": "App"}).status_code
        == 201
    )
    now = datetime.now(UTC)
    foreign_connection = ConnectionRecord(
        id=uuid4(),
        tenant_id="globex",
        provider_code="openai",
        connection_name="Globex",
        base_url="https://api.openai.com/v1",
        encrypted_api_key="test",
        masked_api_key="****",
        additional_config={},
        connection_status="connected",
        last_verified_at=now,
        created_at=now,
        updated_at=now,
    )
    dao.add_connection(foreign_connection)
    created = client.post(
        "/api/v1/keys", json={"name": "Acme key", "tenant_id": "acme", "project_id": "app"}
    )
    assert created.status_code == 201
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {created.json()['api_key']}"},
        json={
            "model": "gpt-4o-mini",
            "connection_id": str(foreign_connection.id),
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert response.status_code == 404
    assert adapter.calls == 0


def test_atomic_micro_usd_reservation_prevents_overspend(
    control_plane_client: tuple[TestClient, SqliteDAO, GovernanceService, _TenantSpyAdapter],
) -> None:
    client, dao, gov_service, _ = control_plane_client
    resp = client.post(
        "/api/v1/keys",
        json={
            "name": "Tight Budget Key",
            "max_cost_usd": 0.002,
            "allowed_models": ["gpt-4o-mini"],
        },
    )
    assert resp.status_code == 201
    raw_key = resp.json()["api_key"]
    key_id = resp.json()["id"]

    # First reservation holds $0.002 (2000 micro-USD) -> succeeds
    rec = gov_service.authenticate_key(raw_key)
    res_id, reserved, _ = gov_service.authorize_resolved_request(
        record=rec,
        resolved_model="gpt-4o-mini",
        user_id="alice",
        reserve_micro_usd=2000,
    )
    assert reserved == 2000

    # Concurrent second reservation while first is in-flight is blocked atomically with 429
    with pytest.raises(Exception) as exc_info:
        gov_service.authorize_resolved_request(
            record=gov_service.authenticate_key(raw_key),
            resolved_model="gpt-4o-mini",
            user_id="bob",
            reserve_micro_usd=2000,
        )
    assert "429" in str(exc_info.value)

    # Settle only 10 tokens (20 micro-USD) -> releases remaining 1980 micro-USD
    gov_service.settle_usage(
        record=rec,
        user_id="alice",
        model="gpt-4o-mini",
        provider_code="openai",
        prompt_tokens=5,
        completion_tokens=5,
        total_tokens=10,
        reserved_micro_usd=reserved,
        reservation_id=res_id,
    )
    updated = client.get(f"/api/v1/keys/{key_id}").json()
    assert updated["reserved_cost_usd"] == 0.0
    assert updated["cost_used_usd"] == 0.000003


def test_tenancy_cache_isolation_graceful_rotation_and_audit(
    control_plane_client: tuple[TestClient, SqliteDAO, GovernanceService, _TenantSpyAdapter],
) -> None:
    client, _, _, adapter = control_plane_client

    # Create two tenants and projects
    assert (
        client.post("/api/v1/tenants", json={"id": "acme", "name": "Acme Corp"}).status_code == 201
    )
    assert (
        client.post(
            "/api/v1/tenants/acme/projects",
            json={"id": "proj-a", "name": "Project A"},
        ).status_code
        == 201
    )
    assert (
        client.post("/api/v1/tenants", json={"id": "globex", "name": "Globex Inc"}).status_code
        == 201
    )
    assert (
        client.post(
            "/api/v1/tenants/globex/projects",
            json={"id": "proj-b", "name": "Project B"},
        ).status_code
        == 201
    )

    k1 = client.post(
        "/api/v1/keys",
        json={"name": "Acme Key", "tenant_id": "acme", "project_id": "proj-a"},
    ).json()
    k2 = client.post(
        "/api/v1/keys",
        json={"name": "Globex Key", "tenant_id": "globex", "project_id": "proj-b"},
    ).json()

    # Identical prompt at temp=0 for acme -> MISS, then acme -> HIT, then globex -> MISS!
    payload = {
        "model": "gpt-4o-mini",
        "messages": [{"role": "user", "content": "hi"}],
        "temperature": 0.0,
    }
    r_acme1 = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {k1['api_key']}"},
        json=payload,
    )
    assert r_acme1.headers["X-Cache"] == "MISS"

    r_acme2 = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {k1['api_key']}"},
        json=payload,
    )
    assert r_acme2.headers["X-Cache"] == "HIT"
    assert r_acme2.json()["choices"][0]["message"]["content"] == "reply-1"

    r_globex = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {k2['api_key']}"},
        json=payload,
    )
    assert r_globex.headers["X-Cache"] == "MISS"
    assert r_globex.json()["choices"][0]["message"]["content"] == "reply-2"
    assert adapter.calls == 2

    # Graceful rotation keeps old key alive for grace_seconds=60
    rot = client.post(f"/api/v1/keys/{k1['id']}/rotate", json={"grace_seconds": 60})
    assert rot.status_code == 200
    old_still_works = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {k1['api_key']}"},
        json=payload,
    )
    assert old_still_works.status_code == 200

    # Immediate kill-switch revoke invalidates both current and grace keys
    rev = client.post(f"/api/v1/keys/{k1['id']}/revoke")
    assert rev.status_code == 200
    assert rev.json()["is_active"] is False

    blocked_after_revoke = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {rot.json()['api_key']}"},
        json=payload,
    )
    assert blocked_after_revoke.status_code == 401

    # Audit trail captures create, rotate, and immediate revoke
    audits = client.get("/api/v1/audit-events?tenant_id=acme").json()
    actions = [a["action"] for a in audits]
    assert "virtual_key.created" in actions
    assert "virtual_key.rotated" in actions
    assert "virtual_key.revoked_immediately" in actions
