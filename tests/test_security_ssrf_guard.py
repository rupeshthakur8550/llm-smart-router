"""SSRF guard (CWE-918): the base-URL validator must fail closed, not open."""

import socket
from pathlib import Path

import pytest

from llm_playground.helpers.security import SecurityError, validate_base_url


def test_unresolvable_host_is_rejected_not_admitted() -> None:
    # Previously returned the URL unchanged (fail-open), letting an attacker pass a name
    # that is unresolved at check time but resolves internally at request time.
    with pytest.raises(SecurityError):
        validate_base_url("https://nxdomain-pentest.invalid/v1", allow_private=False)


def test_metadata_and_private_hosts_still_blocked() -> None:
    for url in (
        "http://169.254.169.254/latest/meta-data",
        "https://metadata.google.internal/v1",
        "https://127.0.0.1/v1",
        "https://[::1]/v1",
        "https://2852039166/v1",  # decimal-encoded 169.254.169.254
    ):
        with pytest.raises(SecurityError):
            validate_base_url(url, allow_private=False)


def test_resolvable_public_host_still_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    # Pin DNS so the test does not depend on the network: 93.184.216.34 is public.
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, None, None, "", ("93.184.216.34", 0))],
    )
    assert validate_base_url("https://api.example.com/v1", allow_private=False) == (
        "https://api.example.com/v1"
    )


def test_embedded_credentials_and_bad_scheme_rejected() -> None:
    with pytest.raises(SecurityError):
        validate_base_url("https://user:pass@api.example.com/v1", allow_private=False)
    with pytest.raises(SecurityError):
        validate_base_url("file:///etc/passwd", allow_private=False)
    with pytest.raises(SecurityError):
        validate_base_url("http://api.example.com/v1", allow_private=False)  # http blocked


def test_denied_management_action_is_audited() -> None:
    """A denied cross-tenant mutation (404) must leave an audit trail (CWE-778)."""
    import importlib
    import os

    from fastapi.testclient import TestClient

    import llm_playground.config as cfg

    os.environ["MANAGEMENT_API_KEY"] = "platform-master-key"
    os.environ["TENANT_MANAGEMENT_KEYS"] = '{"acme":"acme-key"}'
    cfg.get_settings.cache_clear()
    import llm_playground.main as m

    importlib.reload(m)
    client = TestClient(m.app)

    before = client.get("/api/v1/audit-events", headers={"X-Admin-Key": "platform-master-key"})
    # acme tenant admin tries to create a key in a tenant it does not own -> denied 404
    client.post(
        "/api/v1/keys",
        headers={"X-Admin-Key": "acme-key", "X-Actor-ID": "mallory"},
        json={"name": "x", "tenant_id": "globex"},
    )
    after = client.get("/api/v1/audit-events", headers={"X-Admin-Key": "platform-master-key"})
    actions = [e["action"] for e in after.json()]
    assert len(after.json()) > len(before.json())
    assert "management.access_denied" in actions

    os.environ.pop("MANAGEMENT_API_KEY", None)
    os.environ.pop("TENANT_MANAGEMENT_KEYS", None)
    cfg.get_settings.cache_clear()
    importlib.reload(m)


def test_egress_recheck_blocks_rebound_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stored connection whose host now resolves to a private IP is refused at call time."""
    from datetime import UTC, datetime
    from uuid import uuid4

    from fastapi import HTTPException

    from llm_playground.config import Settings
    from llm_playground.dao.base import ConnectionRecord
    from llm_playground.dao.sqlite_dao import SqliteDAO
    from llm_playground.db.database import Database
    from llm_playground.helpers.security import CredentialCipher
    from llm_playground.services.connection_service import ConnectionService

    db = Database(str(tmp_path / "egress.db"))
    dao = SqliteDAO(db)
    settings = Settings(_env_file=None, allow_private_base_urls=False)
    svc = ConnectionService(dao=dao, cipher=CredentialCipher("s"), settings=settings)
    now = datetime.now(UTC)
    rec = ConnectionRecord(
        id=uuid4(),
        tenant_id="default",
        provider_code="openai",
        connection_name="c",
        base_url="https://rebound.example.com/v1",
        encrypted_api_key="",
        masked_api_key="****",
        additional_config={},
        connection_status="connected",
        last_verified_at=now,
        created_at=now,
        updated_at=now,
    )
    dao.add_connection(rec)
    # Simulate DNS rebinding: the host now resolves to an internal IP. monkeypatch restores it.
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, None, None, "", ("10.0.0.5", 0))],
    )
    with pytest.raises(HTTPException) as exc:
        svc.get_adapter_for_record(rec)
    assert exc.value.status_code == 502
    db.close()
