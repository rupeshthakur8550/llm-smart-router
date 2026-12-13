import sqlite3
from collections.abc import Generator
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from llm_playground.api.base import DiscoveredModel
from llm_playground.config import Settings
from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database
from llm_playground.helpers.auth import RequestPrincipal, get_management_principal
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.security import CredentialCipher
from llm_playground.main import app
from llm_playground.routers.deps import get_connection_service, get_dao, get_governance_service
from llm_playground.services.connection_service import ConnectionService
from llm_playground.services.governance_service import GovernanceService


@pytest.fixture
def scoped_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[TestClient, None, None]:
    db = Database(str(tmp_path / "tenant-scope.db"))
    dao = SqliteDAO(db)
    settings = Settings(
        _env_file=None,
        management_api_key="platform-secret",
        tenant_management_keys={"acme": "acme-secret", "globex": "globex-secret"},
    )
    monkeypatch.setattr("llm_playground.helpers.auth.get_settings", lambda: settings)
    connection_service = ConnectionService(
        dao=dao, cipher=CredentialCipher("test-cipher"), settings=settings
    )
    governance_service = GovernanceService(
        dao=dao, limiter=TokenBucketLimiter(), key_pepper="test-pepper"
    )
    app.dependency_overrides[get_dao] = lambda: dao
    app.dependency_overrides[get_connection_service] = lambda: connection_service
    app.dependency_overrides[get_governance_service] = lambda: governance_service
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()
        db.close()


def test_tenant_management_credentials_scope_resources(scoped_client: TestClient) -> None:
    client = scoped_client
    platform = {"X-Admin-Key": "platform-secret"}
    acme = {"X-Admin-Key": "acme-secret"}
    globex = {"X-Admin-Key": "globex-secret"}

    for tenant in ("acme", "globex"):
        assert (
            client.post(
                "/api/v1/tenants", headers=platform, json={"id": tenant, "name": tenant}
            ).status_code
            == 201
        )
        assert (
            client.post(
                f"/api/v1/tenants/{tenant}/projects",
                headers=platform,
                json={"id": f"app-{tenant}", "name": "App"},
            ).status_code
            == 201
        )

    created = client.post(
        "/api/v1/connections",
        headers=globex,
        json={
            "provider_code": "openai",
            "connection_name": "Globex OpenAI",
            "auto_discover": False,
        },
    )
    assert created.status_code == 201
    connection_id = created.json()["id"]

    key = client.post(
        "/api/v1/keys",
        headers=globex,
        json={"name": "Globex key", "tenant_id": "globex", "project_id": "app-globex"},
    )
    assert key.status_code == 201
    key_id = key.json()["id"]

    assert client.get("/api/v1/connections", headers=acme).json() == []
    assert [t["id"] for t in client.get("/api/v1/tenants", headers=acme).json()] == ["acme"]
    assert client.get(f"/api/v1/connections/{connection_id}", headers=acme).status_code == 404
    assert client.delete(f"/api/v1/connections/{connection_id}", headers=acme).status_code == 404
    assert (
        client.patch(
            f"/api/v1/connections/{connection_id}",
            headers=acme,
            json={"connection_name": "Stolen"},
        ).status_code
        == 404
    )
    assert client.post(f"/api/v1/connections/{connection_id}/sync", headers=acme).status_code == 404
    assert (
        client.get(f"/api/v1/connections/{connection_id}/models", headers=acme).status_code == 404
    )
    assert (
        client.post(
            f"/api/v1/connections/{connection_id}/models/test",
            headers=acme,
            json={"model_id": "gpt-4o-mini"},
        ).status_code
        == 404
    )
    assert client.get("/api/v1/models", headers=acme).json() == []
    assert client.get("/api/v1/keys", headers=acme).json() == []
    assert client.get(f"/api/v1/keys/{key_id}", headers=acme).status_code == 404
    assert client.get(f"/api/v1/keys/{key_id}/usage", headers=acme).status_code == 404
    assert client.post(f"/api/v1/keys/{key_id}/rotate", headers=acme).status_code == 404
    assert client.post(f"/api/v1/keys/{key_id}/revoke", headers=acme).status_code == 404
    assert (
        client.post(
            f"/api/v1/keys/{key_id}/revoke-requests",
            headers=acme,
            json={"reason": "Foreign request"},
        ).status_code
        == 404
    )
    assert client.get("/api/v1/audit-events", headers=acme).json() == []
    assert client.get("/api/v1/audit-events?tenant_id=globex", headers=acme).status_code == 404
    assert client.get("/api/v1/tenants/globex/projects", headers=acme).status_code == 404
    assert (
        client.post(
            "/api/v1/keys",
            headers=acme,
            json={"name": "Foreign key", "tenant_id": "globex", "project_id": "app-globex"},
        ).status_code
        == 404
    )
    assert client.get("/api/v1/connections", headers=globex).json()[0]["id"] == connection_id
    assert client.get("/api/v1/connections", headers=platform).status_code == 200
    assert client.get("/api/v1/keys", headers=platform).json()[0]["id"] == key_id


def test_tenant_header_cannot_change_credential_scope(scoped_client: TestClient) -> None:
    response = scoped_client.get(
        "/api/v1/keys",
        headers={"X-Admin-Key": "acme-secret", "X-Tenant-ID": "globex"},
    )
    assert response.status_code == 403
    role_claim = scoped_client.post(
        "/api/v1/tenants",
        headers={"X-Admin-Key": "acme-secret", "X-Role": "platform_admin"},
        json={"id": "forged", "name": "Forged"},
    )
    assert role_claim.status_code == 403


def test_dao_tenant_filters_reject_foreign_records(scoped_client: TestClient) -> None:
    client = scoped_client
    platform = {"X-Admin-Key": "platform-secret"}
    globex = {"X-Admin-Key": "globex-secret"}
    assert (
        client.post(
            "/api/v1/tenants", headers=platform, json={"id": "globex", "name": "Globex"}
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/v1/tenants/globex/projects",
            headers=platform,
            json={"id": "project-globex", "name": "Project"},
        ).status_code
        == 201
    )
    connection = client.post(
        "/api/v1/connections",
        headers=globex,
        json={"provider_code": "openai", "connection_name": "Globex", "auto_discover": False},
    )
    key = client.post(
        "/api/v1/keys",
        headers=globex,
        json={"name": "Globex", "tenant_id": "globex", "project_id": "project-globex"},
    )
    assert connection.status_code == 201
    assert key.status_code == 201
    connection_id = UUID(connection.json()["id"])
    key_id = UUID(key.json()["id"])
    revocation = client.post(
        f"/api/v1/keys/{key_id}/revoke-requests",
        headers=globex,
        json={"reason": "Routine access review"},
    )
    assert revocation.status_code == 201
    request_id = UUID(revocation.json()["id"])
    assert (
        client.post(
            f"/api/v1/keys/revoke-requests/{request_id}/review",
            headers={"X-Admin-Key": "acme-secret"},
            json={"decision": "approve", "reviewed_by": "attacker"},
        ).status_code
        == 404
    )
    assert (
        client.get("/api/v1/keys/revoke-requests", headers={"X-Admin-Key": "acme-secret"}).json()
        == []
    )

    dao = app.dependency_overrides[get_dao]()
    globex_connection = dao.get_connection(connection_id, tenant_id="globex")
    assert globex_connection is not None
    dao.upsert_models(
        globex_connection, [DiscoveredModel(model_id="gpt-4o-mini", display_name="Model")]
    )
    assert dao.list_connections(tenant_id="acme") == []
    assert dao.list_tenants(tenant_id="acme") == []
    assert dao.get_connection(connection_id, tenant_id="acme") is None
    assert dao.list_models(connection_id, tenant_id="acme") == []
    assert len(dao.list_models(connection_id, tenant_id="globex")) == 1
    assert (
        dao.update_model_access_status(connection_id, "gpt-4o-mini", "VERIFIED", tenant_id="acme")
        is False
    )
    assert dao.get_model(connection_id, "gpt-4o-mini").access_status == "DISCOVERED"
    assert dao.delete_connection(connection_id, tenant_id="acme") is False
    assert dao.list_virtual_keys(tenant_id="acme") == []
    assert dao.get_virtual_key(key_id, tenant_id="acme") is None
    assert dao.list_revocation_requests(tenant_id="acme") == []
    assert dao.get_revocation_request(request_id, tenant_id="acme") is None
    assert dao.get_connection(connection_id, tenant_id="globex") is not None
    assert dao.get_virtual_key(key_id, tenant_id="globex") is not None
    assert dao.get_revocation_request(request_id, tenant_id="globex") is not None

    globex_connection.connection_name = "Unexpected update"
    assert dao.update_connection(globex_connection, tenant_id="acme") is False
    assert dao.get_connection(connection_id).connection_name == "Globex"

    globex_key = dao.get_virtual_key(key_id, tenant_id="globex")
    assert globex_key is not None
    globex_key.name = "Unexpected update"
    assert dao.update_virtual_key(globex_key, tenant_id="acme") is False
    assert dao.get_virtual_key(key_id).name == "Globex"

    globex_request = dao.get_revocation_request(request_id, tenant_id="globex")
    assert globex_request is not None
    globex_request.status = "approved"
    assert dao.update_revocation_request(globex_request, tenant_id="acme") is False
    assert dao.get_revocation_request(request_id).status == "pending"


def test_revocation_approval_rolls_back_if_key_update_fails(
    scoped_client: TestClient,
) -> None:
    client = scoped_client
    headers = {"X-Admin-Key": "platform-secret"}
    key = client.post("/api/v1/keys", headers=headers, json={"name": "Rollback key"})
    assert key.status_code == 201
    key_id = UUID(key.json()["id"])
    request = client.post(
        f"/api/v1/keys/{key_id}/revoke-requests",
        headers=headers,
        json={"reason": "Routine access review"},
    )
    assert request.status_code == 201
    request_id = UUID(request.json()["id"])
    dao = app.dependency_overrides[get_dao]()
    dao._db.conn.execute(
        """CREATE TRIGGER fail_key_revoke BEFORE UPDATE OF is_active ON virtual_keys
        WHEN NEW.is_active = 0 BEGIN SELECT RAISE(ABORT, 'injected failure'); END"""
    )
    review_url = f"/api/v1/keys/revoke-requests/{request_id}/review"
    with pytest.raises(sqlite3.IntegrityError, match="injected failure"):
        client.post(
            review_url,
            headers=headers,
            json={"decision": "approve", "reviewed_by": "platform-admin"},
        )
    assert dao.get_revocation_request(request_id).status == "pending"
    assert dao.get_virtual_key(key_id).is_active is True

    dao._db.conn.execute("DROP TRIGGER fail_key_revoke")
    dao._db.conn.execute(
        """CREATE TRIGGER fail_review_audit BEFORE INSERT ON audit_events
        WHEN NEW.action = 'revocation_request.approved'
        BEGIN SELECT RAISE(ABORT, 'audit failure'); END"""
    )
    with pytest.raises(sqlite3.IntegrityError, match="audit failure"):
        client.post(
            review_url,
            headers=headers,
            json={"decision": "approve", "reviewed_by": "spoofed"},
        )
    assert dao.get_revocation_request(request_id).status == "pending"
    assert dao.get_virtual_key(key_id).is_active is True

    dao._db.conn.execute("DROP TRIGGER fail_review_audit")
    approved = client.post(
        review_url,
        headers=headers,
        json={"decision": "approve", "reviewed_by": "spoofed"},
    )
    assert approved.status_code == 200
    assert approved.json()["reviewed_by"] == "platform-admin"
    assert dao.get_revocation_request(request_id).status == "approved"
    assert dao.get_virtual_key(key_id).is_active is False
    assert any(
        event.action == "revocation_request.approved" and event.actor_id == "platform-admin"
        for event in dao.list_audit_events()
    )
    repeated = client.post(
        review_url,
        headers=headers,
        json={"decision": "approve", "reviewed_by": "platform-admin"},
    )
    assert repeated.status_code == 409


def test_management_roles_enforce_read_and_write_permissions(
    scoped_client: TestClient,
) -> None:
    client = scoped_client
    platform = {"X-Admin-Key": "platform-secret"}
    created = client.post("/api/v1/keys", headers=platform, json={"name": "Role test key"})
    assert created.status_code == 201
    key_id = created.json()["id"]

    try:
        app.dependency_overrides[get_management_principal] = lambda: RequestPrincipal(
            tenant_id="default", project_id="default", user_id="developer", roles=("developer",)
        )
        assert client.get("/api/v1/providers").status_code == 200
        assert client.get("/api/v1/models").status_code == 200
        assert client.get("/api/v1/connections").status_code == 200
        assert client.get("/api/v1/keys").status_code == 403
        assert client.get("/api/v1/audit-events").status_code == 403
        assert (
            client.post(
                "/api/v1/connections",
                json={
                    "provider_code": "openai",
                    "connection_name": "Forbidden",
                    "auto_discover": False,
                },
            ).status_code
            == 403
        )

        app.dependency_overrides[get_management_principal] = lambda: RequestPrincipal(
            tenant_id="default", project_id="default", user_id="auditor", roles=("auditor",)
        )
        assert client.get("/api/v1/keys").status_code == 200
        assert client.get(f"/api/v1/keys/{key_id}/usage").status_code == 200
        assert client.get("/api/v1/audit-events").status_code == 200
        assert client.get("/api/v1/connections").status_code == 403
        assert client.post(f"/api/v1/keys/{key_id}/revoke").status_code == 403

        app.dependency_overrides[get_management_principal] = lambda: RequestPrincipal(
            tenant_id="default", project_id="default", user_id="unknown", roles=("unknown",)
        )
        assert client.get("/api/v1/providers").status_code == 403
    finally:
        app.dependency_overrides.pop(get_management_principal, None)
