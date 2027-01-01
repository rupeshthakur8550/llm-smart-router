"""P4.6 Production Security & Operational Readiness Tests:
OIDC/JWT admin auth + JWKS rotation, external provider billing reconciliation, and DR."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import HTTPException

from llm_playground.config import Settings
from llm_playground.dao.base import ProjectRecord, TenantRecord
from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database
from llm_playground.helpers.auth import get_management_principal, require_management_permission
from llm_playground.helpers.oidc_jwt import JWKSCache, verify_management_jwt
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.schemas.keys import VirtualKeyCreateRequest
from llm_playground.services.billing_reconciliation import (
    AnthropicUsageBillingAdapter,
    BillingReconciliationService,
    OpenAIUsageBillingAdapter,
    UnsupportedBillingAdapter,
)
from llm_playground.services.governance_service import GovernanceService


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _int_to_b64u(n: int) -> str:
    length = (n.bit_length() + 7) // 8
    return _b64u(n.to_bytes(length, "big"))


def _make_rsa_jwk(priv: rsa.RSAPrivateKey, kid: str) -> dict[str, object]:
    pub = priv.public_key().public_numbers()
    return {
        "kty": "RSA",
        "kid": kid,
        "use": "sig",
        "alg": "RS256",
        "n": _int_to_b64u(pub.n),
        "e": _int_to_b64u(pub.e),
    }


def _sign_jwt(
    priv: rsa.RSAPrivateKey,
    *,
    kid: str,
    claims: dict[str, object],
    alg: str = "RS256",
) -> str:
    header = _b64u(json.dumps({"alg": alg, "typ": "JWT", "kid": kid}).encode("utf-8"))
    payload = _b64u(json.dumps(claims).encode("utf-8"))
    signing_input = f"{header}.{payload}".encode("ascii")
    sig = priv.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{header}.{payload}.{_b64u(sig)}"


def test_p46_oidc_jwt_auth_rotation_and_negative_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    priv1 = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv2 = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = int(datetime.now(UTC).timestamp())

    jwks1 = json.dumps({"keys": [_make_rsa_jwk(priv1, "k1")]})
    settings = Settings(
        oidc_issuer="https://auth.example.com",
        oidc_audience="llm-gateway-admin",
        oidc_jwks_json=jwks1,
        oidc_required=True,
    )
    cache = JWKSCache()

    # 1. Valid tenant_admin JWT
    tok_ta = _sign_jwt(
        priv1,
        kid="k1",
        claims={
            "sub": "alice",
            "iss": "https://auth.example.com",
            "aud": "llm-gateway-admin",
            "exp": now + 300,
            "nbf": now - 10,
            "tenant_id": "tenant-a",
            "roles": ["tenant_admin"],
        },
    )
    claims = verify_management_jwt(tok_ta, settings=settings, jwks_cache=cache, now_ts=now)
    assert claims.subject == "alice"
    assert claims.tenant_id == "tenant-a"
    assert claims.roles == ("tenant_admin",)

    # 2. Key rotation: k1 + k2 in refreshed JWKS
    settings_rot = settings.model_copy(
        update={
            "oidc_jwks_json": json.dumps(
                {"keys": [_make_rsa_jwk(priv1, "k1"), _make_rsa_jwk(priv2, "k2")]}
            )
        }
    )
    tok_rot = _sign_jwt(
        priv2,
        kid="k2",
        claims={
            "sub": "bob",
            "iss": "https://auth.example.com",
            "aud": "llm-gateway-admin",
            "exp": now + 300,
            "tenant_id": "tenant-a",
            "roles": ["auditor"],
        },
    )
    c_rot = verify_management_jwt(tok_rot, settings=settings_rot, jwks_cache=cache, now_ts=now)
    assert c_rot.roles == ("auditor",)

    # 3. Negative checks: expired, future nbf, wrong issuer, wrong aud, tampered sig, alg=none
    for bad_claims in (
        {
            "sub": "a",
            "iss": "https://auth.example.com",
            "aud": "llm-gateway-admin",
            "exp": now - 5,
            "tenant_id": "t",
            "roles": ["tenant_admin"],
        },
        {
            "sub": "a",
            "iss": "https://auth.example.com",
            "aud": "llm-gateway-admin",
            "exp": now + 60,
            "nbf": now + 60,
            "tenant_id": "t",
            "roles": ["tenant_admin"],
        },
        {
            "sub": "a",
            "iss": "https://evil.example.com",
            "aud": "llm-gateway-admin",
            "exp": now + 60,
            "tenant_id": "t",
            "roles": ["tenant_admin"],
        },
        {
            "sub": "a",
            "iss": "https://auth.example.com",
            "aud": "other-app",
            "exp": now + 60,
            "tenant_id": "t",
            "roles": ["tenant_admin"],
        },
        {
            "sub": "a",
            "iss": "https://auth.example.com",
            "aud": "llm-gateway-admin",
            "exp": now + 60,
            "tenant_id": "t",
            "roles": ["unknown_role"],
        },
    ):
        bad_tok = _sign_jwt(priv1, kid="k1", claims=bad_claims)
        with pytest.raises(HTTPException) as exc:
            verify_management_jwt(bad_tok, settings=settings, jwks_cache=cache, now_ts=now)
        assert exc.value.status_code in (401, 403)

    tampered = tok_ta[:-4] + ("AAAA" if not tok_ta.endswith("AAAA") else "BBBB")
    with pytest.raises(HTTPException) as tamp_exc:
        verify_management_jwt(tampered, settings=settings, jwks_cache=cache, now_ts=now)
    assert tamp_exc.value.status_code == 401

    none_tok = _sign_jwt(
        priv1,
        kid="k1",
        alg="none",
        claims={
            "sub": "a",
            "iss": "https://auth.example.com",
            "aud": "llm-gateway-admin",
            "exp": now + 60,
            "roles": ["platform_admin"],
        },
    )
    with pytest.raises(HTTPException) as none_exc:
        verify_management_jwt(none_tok, settings=settings, jwks_cache=cache, now_ts=now)
    assert none_exc.value.status_code == 401

    # 4. Virtual key Bearer llmp_... cannot authenticate to management endpoints
    monkeypatch.setattr("llm_playground.helpers.auth.get_settings", lambda: settings)
    with pytest.raises(HTTPException) as vk_exc:
        get_management_principal(authorization="Bearer llmp_virtual_key_not_admin")
    assert vk_exc.value.status_code == 403

    # 5. Valid OIDC principal via get_management_principal + RBAC enforcement
    monkeypatch.setattr(
        "llm_playground.helpers.auth.get_settings",
        lambda: settings_rot,
    )
    # Use default cache loaded with settings_rot
    principal = get_management_principal(
        authorization=f"Bearer {tok_rot}",
        x_admin_key=None,
        x_tenant_id=None,
        x_project_id=None,
        x_actor_id=None,
    )
    assert principal.roles == ("auditor",)
    require_management_permission(principal, "audit.read")
    with pytest.raises(HTTPException) as perm_exc:
        require_management_permission(principal, "keys.write")
    assert perm_exc.value.status_code == 403


def test_p46_external_provider_billing_reconciliation_and_dr(tmp_path: Path) -> None:
    dao = SqliteDAO(Database(str(tmp_path / "p46_recon.db")))
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="p46-p")
    now = datetime.now(UTC)
    dao.create_tenant(TenantRecord(id="t1", name="t1", is_active=True, created_at=now))
    dao.create_project(
        ProjectRecord(id="p1", tenant_id="t1", name="p1", is_active=True, created_at=now)
    )
    key = gov.create_key(
        VirtualKeyCreateRequest(name="recon-k", tenant_id="t1", project_id="p1", max_cost_usd=1.0)
    )
    rec = dao.get_virtual_key(key.id, tenant_id="t1")
    assert rec is not None

    # Simulate crash/disconnect -> UNCERTAIN -> expire -> SETTLED_UNCERTAIN
    res_id, _, _ = gov.authorize_resolved_request(
        record=rec,
        resolved_model="gpt-4o-mini",
        user_id="u1",
        input_tokens=20,
        max_output_tokens=50,
        reserve_micro_usd=20_000,
        reserve_tokens=70,
        request_id="req-unc-1",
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

    # Provider billing adapters normalize OpenAI, Anthropic, and mark unsupported engines
    oa = OpenAIUsageBillingAdapter()
    an = AnthropicUsageBillingAdapter()
    unsup = UnsupportedBillingAdapter("ollama")
    assert unsup.supports_billing_api is False
    assert unsup.parse_usage_payload({"data": []}) == []

    ext_records = oa.parse_usage_payload(
        {
            "data": [
                {
                    "id": "ext-1",
                    "request_id": "req-unc-1",
                    "model": "gpt-4o-mini",
                    "input_tokens": 20,
                    "output_tokens": 15,
                    "cost_usd": 0.004,
                },
                {
                    "id": "ext-2",
                    "request_id": "req-matched",
                    "model": "gpt-4o-mini",
                    "input_tokens": 10,
                    "output_tokens": 10,
                    "cost_usd": 0.002,
                },
                {
                    "id": "ext-3",
                    "request_id": "req-mismatch",
                    "model": "gpt-4o-mini",
                    "input_tokens": 10,
                    "output_tokens": 50,
                    "cost_usd": 0.010,
                },
                {
                    "id": "ext-4",
                    "request_id": "req-missing-internal",
                    "model": "gpt-4o-mini",
                    "input_tokens": 10,
                    "output_tokens": 10,
                    "cost_usd": 0.005,
                },
            ]
        }
    )
    an_records = an.parse_usage_payload(
        {
            "data": [
                {
                    "id": "ant-1",
                    "request_id": "req-matched-ant",
                    "model": "claude-haiku-5-5",
                    "input_tokens": 10,
                    "output_tokens": 10,
                    "cost_cents": 0.2,
                }
            ]
        }
    )
    assert len(an_records) == 1
    assert an_records[0].cost_micro_usd == 2_000

    svc = BillingReconciliationService(dao=dao, governance=gov)
    summary = svc.reconcile_external_records(
        ext_records + an_records,
        tenant_id="t1",
        reservation_map={"req-unc-1": res_id},
        internal_costs_by_request={
            "req-matched": 2_000,
            "req-mismatch": 5_000,
            "req-matched-ant": 2_000,
        },
    )
    assert summary.reconciled_uncertain == 1
    assert summary.matched == 2
    assert summary.mismatched == 1
    assert summary.missing_internal == 1

    # Duplicate batch is idempotently ignored
    dup_summary = svc.reconcile_external_records(
        ext_records,
        tenant_id="t1",
        reservation_map={"req-unc-1": res_id},
    )
    assert dup_summary.duplicate_ignored == len(ext_records)
    assert dup_summary.reconciled_uncertain == 0

    after = dao.get_virtual_key(key.id, tenant_id="t1")
    assert after is not None
    assert after.reserved_cost_micro_usd == 0
    assert after.tokens_used == 35
    assert after.cost_used_micro_usd == 4_000
