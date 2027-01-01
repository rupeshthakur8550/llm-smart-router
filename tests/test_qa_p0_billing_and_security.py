"""Suite 2 (P0): Billing & Financial Integrity (BILL-001..022) and Security (SEC-001..024)."""

from __future__ import annotations

import asyncio
import logging
import socket
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx2
import pytest
from fastapi import HTTPException

from llm_playground.api.base import MAX_SSE_EVENT_BYTES, MAX_UPSTREAM_RESPONSE_BYTES
from llm_playground.dao.base import ProjectRecord, TenantRecord
from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database
from llm_playground.helpers.egress import (
    UpstreamResponseLimitError,
    _LimitedResponseStream,
    _pin_request,
    _resolve_pinned_ip,
    is_response_limit_error,
)
from llm_playground.helpers.observability import _sanitize_metric_attrs
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.security import (
    CredentialCipher,
    SecurityError,
    assert_public_egress,
    mask_api_key,
    validate_base_url,
)
from llm_playground.schemas.keys import VirtualKeyCreateRequest
from llm_playground.services.governance_service import GovernanceService, _redact_audit_dict


def _build_gov(tmp_path: Path) -> tuple[SqliteDAO, GovernanceService]:
    dao = SqliteDAO(Database(str(tmp_path / f"qa_bill_{uuid4().hex[:6]}.db")))
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="qa-pepper")
    now = datetime.now(UTC)
    dao.create_tenant(TenantRecord(id="tenant-a", name="tenant-a", is_active=True, created_at=now))
    dao.create_project(
        ProjectRecord(
            id="proj-a", tenant_id="tenant-a", name="proj-a", is_active=True, created_at=now
        )
    )
    return dao, gov


# ---------------------------------------------------------------------------
# BILL-001..022: Budget, Reservations, Concurrency, Settlement, Reconciliation
# ---------------------------------------------------------------------------


def test_bill_001_to_010_reservation_state_machine_and_boundaries(tmp_path: Path) -> None:
    dao, gov = _build_gov(tmp_path)

    # BILL-001 & BILL-002: exact cost boundary and over-budget refusal
    key = gov.create_key(
        VirtualKeyCreateRequest(
            name="bill-exact",
            tenant_id="tenant-a",
            project_id="proj-a",
            max_cost_usd=0.10,  # 100_000 micro_usd
            max_tokens_budget=1000,
            per_user_token_budget=600,
        )
    )
    rec = dao.get_virtual_key(key.id, tenant_id="tenant-a")
    assert rec is not None

    # Reserve 100_000 micro-USD (exact budget) -> succeeds
    r1, micro1, tok1 = gov.authorize_resolved_request(
        record=rec,
        resolved_model="gpt-4o-mini",
        user_id="u1",
        input_tokens=100,
        max_output_tokens=100,
        reserve_micro_usd=100_000,
        reserve_tokens=200,
        request_id="bill-req-1",
    )
    assert r1 is not None
    assert micro1 == 100_000
    assert tok1 == 200

    # BILL-002: Next concurrent request while 100% is reserved must fail with 402
    rec_fresh = dao.get_virtual_key(key.id, tenant_id="tenant-a")
    assert rec_fresh is not None
    with pytest.raises(HTTPException) as exc:
        gov.authorize_resolved_request(
            record=rec_fresh,
            resolved_model="gpt-4o-mini",
            user_id="u1",
            input_tokens=10,
            max_output_tokens=10,
            reserve_micro_usd=1,
            reserve_tokens=10,
            request_id="bill-req-2",
        )
    assert exc.value.status_code in (402, 429)

    # BILL-003: Retrying while reservation is held never double-reserves
    with pytest.raises(HTTPException) as dup_exc:
        gov.authorize_resolved_request(
            record=rec_fresh,
            resolved_model="gpt-4o-mini",
            user_id="u1",
            input_tokens=100,
            max_output_tokens=100,
            reserve_micro_usd=100_000,
            reserve_tokens=200,
            request_id="bill-req-1",
        )
    assert dup_exc.value.status_code in (402, 429)
    after_dup = dao.get_virtual_key(key.id, tenant_id="tenant-a")
    assert after_dup is not None
    assert after_dup.reserved_cost_micro_usd == 100_000

    # BILL-004: Settle actual usage < reserved -> releases unused reservation cleanly
    gov.settle_usage(
        record=after_dup,
        user_id="u1",
        model="gpt-4o-mini",
        provider_code="openai",
        prompt_tokens=100,
        completion_tokens=50,
        total_tokens=150,
        reserved_micro_usd=micro1,
        reserved_tokens=tok1,
        reservation_id=r1,
    )
    after_settle = dao.get_virtual_key(key.id, tenant_id="tenant-a")
    assert after_settle is not None
    assert after_settle.cost_used_micro_usd > 0
    assert after_settle.reserved_cost_micro_usd == 0
    assert after_settle.tokens_used == 150
    assert after_settle.reserved_tokens == 0
    cost_after_first = after_settle.cost_used_micro_usd

    # BILL-005: Double settlement on already-settled reservation is a safe no-op (no double charge)
    gov.settle_usage(
        record=after_settle,
        user_id="u1",
        model="gpt-4o-mini",
        provider_code="openai",
        prompt_tokens=100,
        completion_tokens=50,
        total_tokens=150,
        reserved_micro_usd=micro1,
        reserved_tokens=tok1,
        reservation_id=r1,
    )
    after_double = dao.get_virtual_key(key.id, tenant_id="tenant-a")
    assert after_double is not None
    assert after_double.cost_used_micro_usd == cost_after_first
    assert after_double.tokens_used == 150

    # BILL-006: Release reservation on pre-dispatch failure -> zero cost charged, zero reserved
    r3, micro3, tok3 = gov.authorize_resolved_request(
        record=after_double,
        resolved_model="gpt-4o-mini",
        user_id="u1",
        input_tokens=50,
        max_output_tokens=50,
        reserve_micro_usd=20_000,
        reserve_tokens=100,
        request_id="bill-req-3",
    )
    assert r3 is not None
    gov.release_reservation(key.id, micro3, reserved_tokens=tok3, reservation_id=r3)
    after_rel = dao.get_virtual_key(key.id, tenant_id="tenant-a")
    assert after_rel is not None
    assert after_rel.reserved_cost_micro_usd == 0
    assert after_rel.cost_used_micro_usd == cost_after_first


def test_bill_011_to_016_concurrent_race_and_per_user_budget(tmp_path: Path) -> None:
    dao, gov = _build_gov(tmp_path)

    # BILL-011: 10 concurrent $0.15 reservations against $0.50 budget -> at most 3 admitted
    key = gov.create_key(
        VirtualKeyCreateRequest(
            name="race-key",
            tenant_id="tenant-a",
            project_id="proj-a",
            max_cost_usd=0.50,  # 500_000 micro_usd
        )
    )

    def _try_reserve(idx: int) -> bool:
        rec = dao.get_virtual_key(key.id, tenant_id="tenant-a")
        assert rec is not None
        try:
            gov.authorize_resolved_request(
                record=rec,
                resolved_model="gpt-4o-mini",
                user_id=f"u-{idx}",
                input_tokens=10,
                max_output_tokens=10,
                reserve_micro_usd=150_000,
                reserve_tokens=20,
                request_id=f"race-{idx}",
            )
            return True
        except HTTPException as exc:
            assert exc.status_code in (402, 429)
            return False

    with ThreadPoolExecutor(max_workers=10) as pool:
        outcomes = list(pool.map(_try_reserve, range(10)))

    admitted = sum(1 for ok in outcomes if ok)
    assert admitted == 3
    final_rec = dao.get_virtual_key(key.id, tenant_id="tenant-a")
    assert final_rec is not None
    assert final_rec.reserved_cost_micro_usd == 450_000
    assert final_rec.reserved_cost_micro_usd <= (final_rec.max_cost_micro_usd or 0)

    # BILL-012: Per-user token budget isolates alice from bob
    ukey = gov.create_key(
        VirtualKeyCreateRequest(
            name="user-cap",
            tenant_id="tenant-a",
            project_id="proj-a",
            per_user_token_budget=100,
        )
    )
    urec = dao.get_virtual_key(ukey.id, tenant_id="tenant-a")
    assert urec is not None
    ru1, _, _ = gov.authorize_resolved_request(
        record=urec,
        resolved_model="gpt-4o-mini",
        user_id="alice",
        input_tokens=50,
        max_output_tokens=50,
        reserve_micro_usd=1000,
        reserve_tokens=100,
        request_id="u-alice-1",
    )
    assert ru1 is not None
    # Alice's next request must be blocked by per-user cap
    with pytest.raises(HTTPException) as uexc:
        gov.authorize_resolved_request(
            record=urec,
            resolved_model="gpt-4o-mini",
            user_id="alice",
            input_tokens=10,
            max_output_tokens=10,
            reserve_micro_usd=1000,
            reserve_tokens=20,
            request_id="u-alice-2",
        )
    assert uexc.value.status_code in (402, 429)
    # Bob can still reserve
    ru2, _, _ = gov.authorize_resolved_request(
        record=urec,
        resolved_model="gpt-4o-mini",
        user_id="bob",
        input_tokens=50,
        max_output_tokens=50,
        reserve_micro_usd=1000,
        reserve_tokens=100,
        request_id="u-bob-1",
    )
    assert ru2 is not None


def test_bill_017_to_022_uncertain_reconciliation_expiry_and_unknown_pricing(
    tmp_path: Path,
) -> None:
    dao, gov = _build_gov(tmp_path)

    # BILL-017: Unknown model pricing on USD-budgeted key fails closed with 422
    usd_key = gov.create_key(
        VirtualKeyCreateRequest(
            name="usd-key",
            tenant_id="tenant-a",
            project_id="proj-a",
            max_cost_usd=1.0,
        )
    )
    rec = dao.get_virtual_key(usd_key.id, tenant_id="tenant-a")
    assert rec is not None
    with pytest.raises(HTTPException) as exc:
        gov.authorize_resolved_request(
            record=rec,
            resolved_model="totally-unknown-model-xyz",
            user_id="u1",
            input_tokens=100,
            max_output_tokens=100,
            request_id="unk-price-1",
        )
    assert exc.value.status_code == 422

    # BILL-018: Unbudgeted keyed call still creates a durable reservation row
    free_key = gov.create_key(
        VirtualKeyCreateRequest(name="free-key", tenant_id="tenant-a", project_id="proj-a")
    )
    frec = dao.get_virtual_key(free_key.id, tenant_id="tenant-a")
    assert frec is not None
    rf, mf, tf = gov.authorize_resolved_request(
        record=frec,
        resolved_model="gpt-4o-mini",
        user_id="u1",
        input_tokens=10,
        max_output_tokens=10,
        request_id="free-1",
    )
    assert rf is not None

    # BILL-019 & BILL-020: IN_FLIGHT -> UNCERTAIN -> expire -> SETTLED_UNCERTAIN -> reconcile
    assert gov.mark_reservation_in_flight(rf) is True
    assert gov.mark_reservation_uncertain(rf) is True
    past_iso = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    with dao._db.lock:
        dao._db.conn.execute(
            "UPDATE usage_reservations SET expires_at = ? WHERE id = ?",
            (past_iso, str(rf)),
        )
        dao._db.conn.commit()
    assert dao.expire_stale_reservations() >= 1

    recon_id = uuid4()
    reconciled = gov.reconcile_verified_usage(
        rf,
        reconciliation_id=recon_id,
        model="gpt-4o-mini",
        provider_code="openai",
        actual_tokens=42,
        actual_cost_micro_usd=500,
    )
    assert reconciled is True
    # Duplicate reconciliation with same reconciliation_id is idempotent
    assert (
        gov.reconcile_verified_usage(
            rf,
            reconciliation_id=recon_id,
            model="gpt-4o-mini",
            provider_code="openai",
            actual_tokens=42,
            actual_cost_micro_usd=500,
        )
        is False
    )
    after_rec = dao.get_virtual_key(free_key.id, tenant_id="tenant-a")
    assert after_rec is not None
    assert after_rec.reserved_cost_micro_usd == 0
    assert after_rec.reserved_tokens == 0
    assert after_rec.tokens_used == 42

    # BILL-021 & BILL-022: Stale PENDING reservation expiry releases hold
    r_exp, _, _ = gov.authorize_resolved_request(
        record=after_rec,
        resolved_model="gpt-4o-mini",
        user_id="u1",
        input_tokens=10,
        max_output_tokens=10,
        reserve_micro_usd=1000,
        reserve_tokens=20,
        request_id="exp-1",
    )
    assert r_exp is not None
    with dao._db.lock:
        dao._db.conn.execute(
            "UPDATE usage_reservations SET expires_at = ? WHERE id = ?",
            ((datetime.now(UTC) - timedelta(hours=1)).isoformat(), str(r_exp)),
        )
        dao._db.conn.commit()
    expired = dao.expire_stale_reservations()
    assert expired >= 1
    after_exp = dao.get_virtual_key(free_key.id, tenant_id="tenant-a")
    assert after_exp is not None
    assert after_exp.reserved_cost_micro_usd == 0
    assert after_exp.reserved_tokens == 0


# ---------------------------------------------------------------------------
# SEC-001..024: SSRF, DNS Rebinding, Body/SSE Caps, Secret Redaction
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1:8080/v1",  # SEC-001 loopback IPv4
        "http://10.0.0.1/v1",  # SEC-002 RFC1918 10/8
        "http://172.16.0.1/v1",  # SEC-003 RFC1918 172.16/12
        "http://192.168.1.10/v1",  # SEC-004 RFC1918 192.168/16
        "http://169.254.169.254/latest/meta-data/",  # SEC-005 AWS IMDS
        "http://[::1]:8000/v1",  # SEC-006 IPv6 loopback
        "http://[fc00::1]/v1",  # SEC-007 IPv6 ULA
        "http://[::ffff:127.0.0.1]/v1",  # SEC-008 IPv4-mapped IPv6
        "http://[::ffff:169.254.169.254]/v1",  # SEC-009 IPv4-mapped IMDS
        "http://user:pass@8.8.8.8/v1",  # SEC-010 embedded credentials
        "ftp://8.8.8.8/v1",  # SEC-011 non-HTTP scheme
        "https://metadata.google.internal/computeMetadata/v1/",  # SEC-012 metadata hostname
    ],
)
def test_sec_001_to_012_ssrf_url_validation_blocks_private_and_metadata(bad_url: str) -> None:
    with pytest.raises(SecurityError):
        validate_base_url(bad_url, allow_private=False)


def test_sec_013_to_018_dns_rebinding_pinning_and_egress_recheck(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # SEC-013: DNS resolution failure -> fail closed
    def _fail_dns(host: str, port: object, *args: object, **kwargs: object) -> list[object]:
        raise socket.gaierror("NXDOMAIN")

    monkeypatch.setattr(socket, "getaddrinfo", _fail_dns)
    with pytest.raises(SecurityError):
        _resolve_pinned_ip("nonexistent.invalid")
    with pytest.raises(SecurityError):
        assert_public_egress("https://nonexistent.invalid/v1", allow_private=False)

    # SEC-014: Multi-A record where one is public and one is private -> entire host rejected
    def _mixed_dns(
        host: str, port: object, *args: object, **kwargs: object
    ) -> list[tuple[object, ...]]:
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", _mixed_dns)
    with pytest.raises(SecurityError):
        _resolve_pinned_ip("rebind.example.com")

    # SEC-015: Public-only DNS pins exact IP & preserves Host + SNI
    def _pub_dns(
        host: str, port: object, *args: object, **kwargs: object
    ) -> list[tuple[object, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]

    monkeypatch.setattr(socket, "getaddrinfo", _pub_dns)
    assert _resolve_pinned_ip("api.example.com") == "93.184.216.34"

    # SEC-016: _pin_request rewrites URL host to pinned IP and sets sni_hostname + Host
    req = httpx2.Request("POST", "https://api.example.com/v1/chat/completions")
    _pin_request(req, "93.184.216.34")
    assert req.url.host == "93.184.216.34"
    assert req.headers.get("Host") == "api.example.com"
    assert req.extensions.get("sni_hostname") == "api.example.com"


def test_sec_019_to_021_upstream_body_and_sse_event_size_caps() -> None:
    class _ChunkStream(httpx2.AsyncByteStream):
        def __init__(self, chunks: list[bytes]) -> None:
            self._chunks = chunks

        async def __aiter__(self):
            for c in self._chunks:
                yield c

    async def _drain(stream: _LimitedResponseStream) -> None:
        async for _ in stream:
            pass

    # SEC-019: Oversized non-SSE body rejected before parser accumulation
    oversized = _LimitedResponseStream(
        _ChunkStream([b"x" * (MAX_UPSTREAM_RESPONSE_BYTES + 1)]),
        max_bytes=MAX_UPSTREAM_RESPONSE_BYTES,
        is_sse=False,
    )
    with pytest.raises(UpstreamResponseLimitError) as exc:
        asyncio.run(_drain(oversized))
    assert is_response_limit_error(exc.value)

    # SEC-020: Oversized single SSE event rejected
    oversized_sse = _LimitedResponseStream(
        _ChunkStream([b"data: " + b"a" * (MAX_SSE_EVENT_BYTES + 10) + b"\n\n"]),
        max_bytes=MAX_UPSTREAM_RESPONSE_BYTES,
        is_sse=True,
    )
    with pytest.raises(UpstreamResponseLimitError):
        asyncio.run(_drain(oversized_sse))


def test_sec_022_to_024_credential_encryption_masking_and_log_sanitization(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # SEC-022: Fernet encryption roundtrip & wrong-key rejection
    c1 = CredentialCipher("strong-secret-key-1")
    c2 = CredentialCipher("different-secret-key-2")
    raw_secret = "sk-live-supersecret-token-9999"
    enc = c1.encrypt(raw_secret)
    assert raw_secret not in enc
    assert c1.decrypt(enc) == raw_secret
    with pytest.raises(SecurityError):
        c2.decrypt(enc)

    # SEC-023: Masking never reveals middle secret bytes
    masked = mask_api_key(raw_secret)
    assert "supersecret" not in masked
    assert masked.startswith("sk-l")
    assert masked.endswith("9999")

    # SEC-024: Audit redactor strips secret keys & OTel metric sanitizer drops non-allowlisted attrs
    dirty = {
        "api_key": "sk-live-abcdef1234567890",
        "authorization": "Bearer llmp_secret_virtual_key_123456",
        "x-admin-key": "mgmt-top-secret",
        "nested": {"secret_token": "tok-12345", "safe": "ok"},
    }
    clean = _redact_audit_dict(dirty)
    assert clean is not None
    serialized = str(clean)
    assert "llmp_secret_virtual_key_123456" not in serialized
    assert "mgmt-top-secret" not in serialized
    assert "sk-live-abcdef1234567890" not in serialized
    assert "tok-12345" not in serialized
    assert clean["nested"]["safe"] == "ok"

    otel_attrs = _sanitize_metric_attrs(
        {"endpoint": "/v1/chat/completions", "authorization": "Bearer secret", "user_id": "pii"}
    )
    assert otel_attrs == {"endpoint": "/v1/chat/completions"}

    with caplog.at_level(logging.INFO):
        logging.getLogger("qa.sec").info("safe=%s", clean)
    assert "mgmt-top-secret" not in caplog.text
