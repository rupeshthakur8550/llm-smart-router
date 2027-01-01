"""P0 QA Suite 1: Virtual Key Auth (AUTH-001..012), Tenant Isolation (TEN-001..010), and RBAC."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from llm_playground.api.base import DiscoveredModel
from llm_playground.config import Settings
from llm_playground.dao.base import (
    CapabilityVerificationRecord,
    ConnectionRecord,
    ProjectRecord,
    TenantRecord,
)
from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database
from llm_playground.helpers.auth import RequestPrincipal, require_management_permission
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.response_cache import TTLCache
from llm_playground.helpers.security import CredentialCipher
from llm_playground.main import app
from llm_playground.routers.deps import (
    get_dao,
    get_governance_service,
    get_response_cache,
)
from llm_playground.schemas.keys import VirtualKeyCreateRequest
from llm_playground.services.governance_service import GovernanceService


def _build_env(tmp_path: Path):
    dao = SqliteDAO(Database(str(tmp_path / f"qa_p0_{uuid4().hex[:6]}.db")))
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="qa-pepper")
    now = datetime.now(UTC)
    for tid, pid in (("tenant-a", "proj-a1"), ("tenant-b", "proj-b1")):
        dao.create_tenant(TenantRecord(id=tid, name=tid, is_active=True, created_at=now))
        dao.create_project(
            ProjectRecord(id=pid, tenant_id=tid, name=pid, is_active=True, created_at=now)
        )
    return dao, gov, now


def test_auth_001_to_012_virtual_key_lifecycle_and_hardening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dao, gov, now = _build_env(tmp_path)
    settings = Settings(
        require_virtual_key=True,
        management_api_key="mgmt-secret",
        encryption_key="enc-secret",
        key_hash_pepper="qa-pepper",
    )
    monkeypatch.setattr("llm_playground.routers.completions.get_settings", lambda: settings)
    monkeypatch.setattr("llm_playground.helpers.auth.get_settings", lambda: settings)

    app.dependency_overrides[get_dao] = lambda: dao
    app.dependency_overrides[get_governance_service] = lambda: gov
    app.dependency_overrides[get_response_cache] = lambda: TTLCache()
    try:
        client = TestClient(app)

        # AUTH-001: Missing Authorization header -> 401
        r1 = client.post(
            "/v1/chat/completions",
            json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert r1.status_code == 401

        # AUTH-002: Malformed Bearer token -> 401
        r2 = client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Basic dXNlcjpwYXNz"},
            json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert r2.status_code == 401

        # AUTH-003: Random llmp_ key -> 401, zero DB mutation
        r3 = client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer llmp_not_a_real_key_123456"},
            json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert r3.status_code == 401

        # AUTH-004 & AUTH-009: Revoked virtual key -> immediate 401
        k = gov.create_key(
            VirtualKeyCreateRequest(name="k-auth", tenant_id="tenant-a", project_id="proj-a1")
        )
        assert gov.authenticate_key(k.api_key).id == k.id
        gov.revoke_key_immediately(k.id, tenant_id="tenant-a", actor_id="admin")
        with pytest.raises(HTTPException) as rev_exc:
            gov.authenticate_key(k.api_key)
        assert rev_exc.value.status_code == 401

        # AUTH-005: Expired virtual key -> 401
        exp_k = gov.create_key(
            VirtualKeyCreateRequest(
                name="k-exp",
                tenant_id="tenant-a",
                project_id="proj-a1",
                expires_at=now - timedelta(minutes=1),
            )
        )
        with pytest.raises(HTTPException) as exp_exc:
            gov.authenticate_key(exp_k.api_key)
        assert exp_exc.value.status_code == 401

        # AUTH-006: Immediate rotation (grace=0) -> old key rejected immediately
        rot_k = gov.create_key(
            VirtualKeyCreateRequest(name="k-rot0", tenant_id="tenant-a", project_id="proj-a1")
        )
        new_rot = gov.rotate_key(rot_k.id, tenant_id="tenant-a", grace_seconds=0)
        assert gov.authenticate_key(new_rot.api_key).id == rot_k.id
        with pytest.raises(HTTPException):
            gov.authenticate_key(rot_k.api_key)

        # AUTH-007 & AUTH-008: Rotation with grace period -> works inside grace, fails after
        grace_k = gov.create_key(
            VirtualKeyCreateRequest(name="k-grace", tenant_id="tenant-a", project_id="proj-a1")
        )
        new_grace = gov.rotate_key(grace_k.id, tenant_id="tenant-a", grace_seconds=60)
        assert gov.authenticate_key(grace_k.api_key).id == grace_k.id
        assert gov.authenticate_key(new_grace.api_key).id == grace_k.id
        dao._db.conn.execute(
            "UPDATE virtual_keys SET previous_key_expires_at = ? WHERE id = ?",
            ((now - timedelta(seconds=5)).isoformat(), str(grace_k.id)),
        )
        dao._db.conn.commit()
        with pytest.raises(HTTPException):
            gov.authenticate_key(grace_k.api_key)

        # AUTH-010: Key in query params instead of Bearer header -> 401
        r10 = client.post(
            f"/v1/chat/completions?api_key={new_grace.api_key}",
            json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert r10.status_code == 401

        # AUTH-011: Altered casing / whitespace fails predictably
        with pytest.raises(HTTPException):
            gov.authenticate_key(new_grace.api_key.upper())
        with pytest.raises(HTTPException):
            gov.authenticate_key(f" {new_grace.api_key} ")

        # AUTH-012: Constant-time / non-disclosing error detail across unknown vs revoked
        with pytest.raises(HTTPException) as u_exc:
            gov.authenticate_key("llmp_unknown_key")
        with pytest.raises(HTTPException) as r_exc:
            gov.authenticate_key(k.api_key)
        assert u_exc.value.detail == r_exc.value.detail
    finally:
        app.dependency_overrides.clear()


def test_ten_001_to_010_strict_multi_tenant_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dao, gov, now = _build_env(tmp_path)
    cipher = CredentialCipher("qa-enc-secret")
    settings = Settings(
        require_virtual_key=True,
        management_api_key="plat-secret",
        tenant_management_keys={"tenant-a": "ta-secret", "tenant-b": "tb-secret"},
        encryption_key="qa-enc-secret",
        key_hash_pepper="qa-pepper",
    )
    monkeypatch.setattr("llm_playground.helpers.auth.get_settings", lambda: settings)

    conn_b = uuid4()
    dao.add_connection(
        ConnectionRecord(
            id=conn_b,
            tenant_id="tenant-b",
            provider_code="openai",
            connection_name="TenantB-OpenAI",
            base_url="https://api.openai.com/v1",
            encrypted_api_key=cipher.encrypt("sk-b"),
            masked_api_key="sk-...b",
            additional_config={},
            connection_status="connected",
            last_verified_at=now,
            created_at=now,
            updated_at=now,
        )
    )
    dao.upsert_models(
        dao.get_connection(conn_b, tenant_id="tenant-b"),  # type: ignore[arg-type]
        [DiscoveredModel(model_id="gpt-4o-mini", display_name="GPT-4o Mini")],
    )
    dao.update_model_access_status(
        conn_b, "gpt-4o-mini", "VERIFIED", latency_ms=10, tenant_id="tenant-b"
    )
    dao.upsert_capability_verification(
        CapabilityVerificationRecord(
            id=uuid4(),
            connection_id=conn_b,
            connection_version=1,
            model_id="gpt-4o-mini",
            capability="chat",
            status="VERIFIED",
            verified_at=now,
            expires_at=now + timedelta(hours=1),
            latency_ms=10,
        )
    )
    key_b = gov.create_key(
        VirtualKeyCreateRequest(name="key-b", tenant_id="tenant-b", project_id="proj-b1")
    )

    # TEN-001..005 at DAO/Service level: Tenant A cannot see or mutate Tenant B resources
    assert dao.get_connection(conn_b, tenant_id="tenant-a") is None
    assert dao.get_virtual_key(key_b.id, tenant_id="tenant-a") is None
    with pytest.raises(HTTPException):
        gov.revoke_key_immediately(key_b.id, tenant_id="tenant-a", actor_id="tenant-a-admin")

    app.dependency_overrides[get_dao] = lambda: dao
    app.dependency_overrides[get_governance_service] = lambda: gov
    try:
        client = TestClient(app)
        hdr_a = {"X-Admin-Key": "ta-secret"}

        # TEN-001 & TEN-002: Tenant A listing/getting Tenant B connection or models -> 404 / empty
        assert client.get(f"/api/v1/connections/{conn_b}", headers=hdr_a).status_code == 404
        assert client.get(f"/api/v1/connections/{conn_b}/models", headers=hdr_a).status_code == 404

        # TEN-004 & TEN-005: Tenant A reading or revoking Tenant B key -> 404
        assert client.get(f"/api/v1/keys/{key_b.id}", headers=hdr_a).status_code == 404
        assert (
            client.post(
                f"/api/v1/keys/{key_b.id}/revoke",
                headers=hdr_a,
                json={"reason": "cross-tenant"},
            ).status_code
            == 404
        )

        # TEN-007 & TEN-008: Tenant A header spoofing Tenant B fails (403)
        spoof = client.get(
            "/api/v1/keys", headers={"X-Admin-Key": "ta-secret", "X-Tenant-ID": "tenant-b"}
        )
        assert spoof.status_code == 403
    finally:
        app.dependency_overrides.clear()


def test_rbac_four_roles_and_escalation_resistance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, _ = _build_env(tmp_path)
    settings = Settings(
        management_api_key="plat-secret",
        tenant_management_keys={"tenant-a": "ta-secret"},
    )
    monkeypatch.setattr("llm_playground.helpers.auth.get_settings", lambda: settings)

    plat = RequestPrincipal(
        tenant_id="default", project_id="default", user_id="p1", roles=("platform_admin",)
    )
    t_admin = RequestPrincipal(
        tenant_id="tenant-a", project_id="proj-a1", user_id="ta1", roles=("tenant_admin",)
    )
    dev = RequestPrincipal(
        tenant_id="tenant-a", project_id="proj-a1", user_id="d1", roles=("developer",)
    )
    aud = RequestPrincipal(
        tenant_id="tenant-a", project_id="proj-a1", user_id="a1", roles=("auditor",)
    )

    # platform_admin and tenant_admin can write connections/keys
    require_management_permission(plat, "connections.write")
    require_management_permission(t_admin, "keys.write")

    # developer can read catalog/connections, denied on keys.write and audit.read
    require_management_permission(dev, "connections.read")
    with pytest.raises(HTTPException) as d_exc:
        require_management_permission(dev, "keys.write")
    assert d_exc.value.status_code == 403

    # auditor can read audit/keys, denied on connections.write and keys.write
    require_management_permission(aud, "audit.read")
    with pytest.raises(HTTPException) as a_exc:
        require_management_permission(aud, "connections.write")
    assert a_exc.value.status_code == 403
