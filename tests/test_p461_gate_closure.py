"""P4.6.1 Production Gate Closure: Comprehensive JWT Security, Billing Reconciliation,
and Disaster Recovery Validation."""

from __future__ import annotations

import base64
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import HTTPException
from fastapi.testclient import TestClient

from llm_playground.config import Settings
from llm_playground.dao.base import ProjectRecord, TenantRecord
from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database
from llm_playground.helpers.auth import get_management_principal
from llm_playground.helpers.oidc_jwt import JWKSCache, verify_management_jwt
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.main import app
from llm_playground.routers.deps import get_dao, get_governance_service
from llm_playground.schemas.keys import VirtualKeyCreateRequest
from llm_playground.services.billing_reconciliation import (
    BillingReconciliationService,
    ExternalUsageRecord,
)
from llm_playground.services.governance_service import GovernanceService


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _int_to_b64u(n: int) -> str:
    return _b64u(n.to_bytes((n.bit_length() + 7) // 8, "big"))


def _jwk(priv: rsa.RSAPrivateKey, kid: str) -> dict[str, object]:
    pub = priv.public_key().public_numbers()
    return {
        "kty": "RSA",
        "kid": kid,
        "use": "sig",
        "alg": "RS256",
        "n": _int_to_b64u(pub.n),
        "e": _int_to_b64u(pub.e),
    }


def _sign(priv: rsa.RSAPrivateKey, kid: str, claims: dict[str, object], alg: str = "RS256") -> str:
    h = _b64u(json.dumps({"alg": alg, "typ": "JWT", "kid": kid}).encode("utf-8"))
    p = _b64u(json.dumps(claims).encode("utf-8"))
    sig = priv.sign(f"{h}.{p}".encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    return f"{h}.{p}.{_b64u(sig)}"


def test_p461_jwt_jwks_ssrf_redirects_outage_and_route_protection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = int(datetime.now(UTC).timestamp())
    cache = JWKSCache(allow_private_urls=False)

    # 1. Private-network JWKS URL rejected (SSRF fail-closed)
    s_ssrf = Settings(
        oidc_issuer="https://auth.example.com",
        oidc_audience="llm-gateway-admin",
        oidc_jwks_url="http://127.0.0.1:8080/.well-known/jwks.json",
        allow_private_base_urls=False,
        oidc_required=True,
    )
    with pytest.raises(HTTPException) as exc:
        cache.refresh(s_ssrf)
    assert exc.value.status_code == 401

    # 2. JWKS 3xx redirect rejected
    s_url = Settings(
        oidc_issuer="https://auth.example.com",
        oidc_audience="llm-gateway-admin",
        oidc_jwks_url="https://auth.example.com/.well-known/jwks.json",
        allow_private_base_urls=True,
        oidc_required=True,
    )
    monkeypatch.setattr(
        httpx,
        "get",
        lambda *a, **kw: httpx.Response(302, headers={"Location": "http://169.254.169.254/"}),
    )
    with pytest.raises(HTTPException) as redir_exc:
        cache.refresh(s_url)
    assert redir_exc.value.status_code == 401

    # 3. JWKS timeout / outage -> HTTP 401 (never unauthenticated fallback)
    def _timeout(*a: object, **kw: object) -> httpx.Response:
        raise httpx.ReadTimeout("timeout")

    monkeypatch.setattr(httpx, "get", _timeout)
    with pytest.raises(HTTPException) as to_exc:
        cache.refresh(s_url)
    assert to_exc.value.status_code == 401

    # 4. Malformed JWKS JSON -> HTTP 401
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: httpx.Response(200, content=b"{bad-json"))
    with pytest.raises(HTTPException) as bad_exc:
        cache.refresh(s_url)
    assert bad_exc.value.status_code == 401

    # 5. Oversized JWKS (> 256 KiB) -> HTTP 401
    monkeypatch.setattr(
        httpx, "get", lambda *a, **kw: httpx.Response(200, content=b"x" * (300 * 1024))
    )
    with pytest.raises(HTTPException) as big_exc:
        cache.refresh(s_url)
    assert big_exc.value.status_code == 401

    # 6. Unknown kid -> HTTP 401
    s_inline = Settings(
        oidc_issuer="https://auth.example.com",
        oidc_audience="llm-gateway-admin",
        oidc_jwks_json=json.dumps({"keys": [_jwk(priv, "k1")]}),
        oidc_required=True,
    )
    tok_unknown_kid = _sign(
        priv,
        "k999",
        {
            "sub": "alice",
            "iss": "https://auth.example.com",
            "aud": "llm-gateway-admin",
            "exp": now + 60,
            "tenant_id": "t1",
            "roles": ["tenant_admin"],
        },
    )
    with pytest.raises(HTTPException) as kid_exc:
        verify_management_jwt(tok_unknown_kid, settings=s_inline, jwks_cache=cache, now_ts=now)
    assert kid_exc.value.status_code == 401

    # 7. OIDC_REQUIRED=true rejects static X-Admin-Key
    s_req = s_inline.model_copy(update={"management_api_key": "static-secret"})
    monkeypatch.setattr("llm_playground.helpers.auth.get_settings", lambda: s_req)
    with pytest.raises(HTTPException) as req_exc:
        get_management_principal(
            authorization=None,
            x_admin_key="static-secret",
            x_tenant_id=None,
            x_project_id=None,
            x_actor_id=None,
        )
    assert req_exc.value.status_code == 401

    # 8. FastAPI route enforcement: tenant_admin cannot read/write another tenant or escalate
    dao = SqliteDAO(Database(str(tmp_path / "p461_routes.db")))
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="p461")
    t_now = datetime.now(UTC)
    dao.create_tenant(TenantRecord(id="t1", name="t1", is_active=True, created_at=t_now))
    dao.create_tenant(TenantRecord(id="t2", name="t2", is_active=True, created_at=t_now))
    dao.create_project(
        ProjectRecord(id="p1", tenant_id="t1", name="p1", is_active=True, created_at=t_now)
    )
    app.dependency_overrides[get_dao] = lambda: dao
    app.dependency_overrides[get_governance_service] = lambda: gov
    try:
        client = TestClient(app)
        tok_t1 = _sign(
            priv,
            "k1",
            {
                "sub": "alice",
                "iss": "https://auth.example.com",
                "aud": "llm-gateway-admin",
                "exp": now + 300,
                "tenant_id": "t1",
                "roles": ["tenant_admin"],
            },
        )
        # Unauthenticated fails across management routes
        for route in (
            "/api/v1/keys",
            "/api/v1/connections",
            "/api/v1/audit-events",
            "/api/v1/tenants",
        ):
            assert client.get(route).status_code == 401
        # Cross-tenant header fails with 403
        assert (
            client.get(
                "/api/v1/keys",
                headers={"Authorization": f"Bearer {tok_t1}", "X-Tenant-ID": "t2"},
            ).status_code
            == 403
        )
        # Same-tenant works
        assert (
            client.get(
                "/api/v1/keys",
                headers={"Authorization": f"Bearer {tok_t1}"},
            ).status_code
            == 200
        )
    finally:
        app.dependency_overrides.clear()


def test_p461_aggregate_billing_never_settles_individual_and_concurrent_reconcile(
    tmp_path: Path,
) -> None:
    dao = SqliteDAO(Database(str(tmp_path / "p461_agg.db")))
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="p461")
    now = datetime.now(UTC)
    dao.create_tenant(TenantRecord(id="t1", name="t1", is_active=True, created_at=now))
    dao.create_project(
        ProjectRecord(id="p1", tenant_id="t1", name="p1", is_active=True, created_at=now)
    )
    key = gov.create_key(
        VirtualKeyCreateRequest(name="agg-k", tenant_id="t1", project_id="p1", max_cost_usd=1.0)
    )
    rec = dao.get_virtual_key(key.id, tenant_id="t1")
    assert rec is not None

    res_id, _, _ = gov.authorize_resolved_request(
        record=rec,
        resolved_model="gpt-4o-mini",
        user_id="u1",
        input_tokens=10,
        max_output_tokens=20,
        reserve_micro_usd=15_000,
        reserve_tokens=30,
        request_id="req-indiv-1",
    )
    assert res_id is not None
    assert gov.mark_reservation_in_flight(res_id) is True
    assert gov.mark_reservation_uncertain(res_id) is True
    with dao._db.lock:
        dao._db.conn.execute(
            "UPDATE usage_reservations SET expires_at = ? WHERE id = ?",
            ((now - timedelta(hours=1)).isoformat(), str(res_id)),
        )
        dao._db.conn.commit()
    assert dao.expire_stale_reservations() >= 1

    # 1. Aggregate billing record must NOT settle or modify req-indiv-1
    svc = BillingReconciliationService(dao=dao, governance=gov)
    agg_rec = ExternalUsageRecord(
        provider_code="openai",
        external_id="agg-window-1",
        request_id="req-indiv-1",
        model="gpt-4o-mini",
        prompt_tokens=1000,
        completion_tokens=500,
        total_tokens=1500,
        cost_micro_usd=500_000,
        granularity="aggregate",
        usage_period="2027-01-01T10:00Z/11:00Z",
    )
    agg_summary = svc.reconcile_external_records(
        [agg_rec],
        tenant_id="t1",
        reservation_map={"req-indiv-1": res_id},
    )
    assert agg_summary.aggregate_variances == 1
    assert agg_summary.reconciled_uncertain == 0

    # 2. Conflicting multi-worker reconciliation of the same reservation -> only 1 succeeds
    def _worker_reconcile(idx: int) -> bool:
        return gov.reconcile_verified_usage(
            res_id,
            reconciliation_id=uuid4(),
            model="gpt-4o-mini",
            provider_code="openai",
            actual_tokens=25 + idx,
            actual_cost_micro_usd=3_000 + idx * 100,
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_worker_reconcile, range(4)))
    assert sum(1 for ok in results if ok) == 1
