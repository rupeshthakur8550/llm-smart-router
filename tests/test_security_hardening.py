"""Regression tests for M2 (error leak), M3 (stable key), L1 (health), SSRF IP pinning."""

import socket
from collections.abc import AsyncIterator, Generator

import httpx2
import pytest
from fastapi.testclient import TestClient

from llm_playground.api.base import (
    BaseLLMProvider,
    DiscoveredModel,
    ProviderError,
)
from llm_playground.config import Settings
from llm_playground.dao.base import InMemoryDAO
from llm_playground.helpers.egress import _pin_request, build_pinned_http_client
from llm_playground.helpers.security import CredentialCipher, SecurityError
from llm_playground.main import app
from llm_playground.routers.deps import get_governance_service, get_inference_service
from llm_playground.services.connection_service import ConnectionService
from llm_playground.services.governance_service import GovernanceService
from llm_playground.services.inference_service import InferenceService

_LEAK = "sk-live-SECRET-key at https://internal.corp.local/v1"


class _LeakyAdapter(BaseLLMProvider):
    async def validate_connection(self) -> tuple[bool, str]:
        return True, "ok"

    async def list_models(self) -> list[DiscoveredModel]:
        return []

    async def verify_model(self, model_id: str) -> tuple[str, str | None]:
        return "VERIFIED", None

    async def chat_completion(self, *, model, messages, temperature=0.7, max_tokens=None):  # type: ignore[no-untyped-def]
        raise ProviderError(_LEAK, status_code=401, code="AUTHENTICATION_FAILED")

    async def stream_completion(  # type: ignore[no-untyped-def]
        self, *, model, messages, temperature=0.7, max_tokens=None
    ) -> AsyncIterator[str]:
        yield "x "
        raise ProviderError(_LEAK, status_code=401, code="AUTHENTICATION_FAILED")

    async def create_embeddings(self, *, model, inputs):  # type: ignore[no-untyped-def]
        raise ProviderError(_LEAK, status_code=401, code="AUTHENTICATION_FAILED")


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Generator[TestClient, None, None]:
    dao = InMemoryDAO()
    settings = Settings(_env_file=None, openai_api_key="sk-real")
    conn = ConnectionService(dao=dao, cipher=CredentialCipher("s"), settings=settings)
    inf = InferenceService(dao=dao, connection_service=conn, settings=settings)
    gov = GovernanceService(
        dao=dao,
        limiter=__import__(
            "llm_playground.helpers.rate_limiter", fromlist=["TokenBucketLimiter"]
        ).TokenBucketLimiter(),
    )
    monkeypatch.setattr(
        "llm_playground.services.inference_service.create_provider_adapter",
        lambda **kwargs: _LeakyAdapter(),
    )
    app.dependency_overrides[get_governance_service] = lambda: gov
    app.dependency_overrides[get_inference_service] = lambda: inf
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def test_m2_chat_error_does_not_leak_upstream_detail(client: TestClient) -> None:
    r = client.post(
        "/v1/chat/completions",
        json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert r.status_code == 401
    assert "SECRET" not in r.text and "internal.corp" not in r.text
    assert r.json()["detail"] == "Upstream provider rejected the gateway credentials."


def test_m2_embeddings_error_does_not_leak(client: TestClient) -> None:
    r = client.post("/v1/embeddings", json={"model": "text-embedding-3-small", "input": "hi"})
    assert r.status_code == 401
    assert "SECRET" not in r.text


def test_m2_stream_error_event_does_not_leak(client: TestClient) -> None:
    r = client.post(
        "/v1/chat/completions",
        json={
            "model": "gpt-4o-mini",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": True,
        },
    )
    assert r.status_code == 200
    assert "SECRET" not in r.text and "internal.corp" not in r.text


def test_m3_encryption_key_is_stable_across_instances() -> None:
    # A fresh cipher with no key must decrypt what another no-key cipher encrypted; the old
    # ephemeral Fernet.generate_key() made this impossible (data loss on restart / per worker).
    token = CredentialCipher(None).encrypt("sk-secret")
    assert CredentialCipher(None).decrypt(token) == "sk-secret"


def test_l1_health_does_not_disclose_base_url(client: TestClient) -> None:
    body = client.get("/health").json()
    assert "base_url" not in body
    assert body["status"] == "ok"


def test_ssrf_pin_rewrites_to_ip_keeps_host_and_sni() -> None:
    req = httpx2.Request("GET", "https://api.example.com/v1/models")
    _pin_request(req, "93.184.216.34")
    assert req.url.host == "93.184.216.34"
    assert req.headers["Host"] == "api.example.com"
    assert req.extensions["sni_hostname"] == "api.example.com"


def test_ssrf_pin_disabled_in_dev_returns_none() -> None:
    assert (
        build_pinned_http_client("https://api.example.com/v1", timeout=5, allow_private=True)
        is None
    )


def test_ssrf_pin_blocks_private_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, None, None, "", ("10.0.0.9", 0))],
    )
    with pytest.raises(SecurityError):
        build_pinned_http_client("https://rebind.evil/v1", timeout=5, allow_private=False)


def test_ssrf_pin_follows_no_redirects(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, None, None, "", ("93.184.216.34", 0))],
    )
    pinned = build_pinned_http_client("https://api.example.com/v1", timeout=5, allow_private=False)
    assert pinned is not None
    assert pinned.follow_redirects is False


def test_additional_config_secrets_encrypted_at_rest_and_redacted_on_read() -> None:
    from llm_playground.helpers.security import (
        decrypt_config_secrets,
        encrypt_config_secrets,
        redact_config_secrets,
    )
    from llm_playground.schemas.connections import ConnectionCreateRequest, ConnectionUpdateRequest

    cipher = CredentialCipher("unit-test-secret")
    raw_cfg: dict[str, object] = {
        "region": "us-east-1",
        "deployment_name": "gpt-prod",
        "monkey": "not-a-secret",
        "aws_secret_access_key": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        "credentials": {"client_secret": "s3cr3t-value", "nested_token": "tok-123"},
    }

    encrypted = encrypt_config_secrets(raw_cfg, cipher)
    assert encrypted["region"] == "us-east-1"
    assert encrypted["monkey"] == "not-a-secret"
    assert isinstance(encrypted["aws_secret_access_key"], str)
    assert encrypted["aws_secret_access_key"].startswith("enc::")
    assert "wJalrXUtnFEMI" not in encrypted["aws_secret_access_key"]
    assert isinstance(encrypted["credentials"], dict)
    assert str(encrypted["credentials"]["client_secret"]).startswith("enc::")
    assert encrypt_config_secrets(encrypted, cipher) == encrypted  # idempotent

    assert decrypt_config_secrets(encrypted, cipher) == raw_cfg

    redacted = redact_config_secrets(encrypted)
    assert redacted["region"] == "us-east-1"
    assert redacted["aws_secret_access_key"] == "***REDACTED***"
    assert redacted["credentials"] == {
        "client_secret": "***REDACTED***",
        "nested_token": "***REDACTED***",
    }

    # Verify ConnectionService encrypts on create/update and redacts on read
    import asyncio

    dao = InMemoryDAO()
    svc = ConnectionService(dao=dao, cipher=cipher, settings=Settings(_env_file=None))
    created = asyncio.run(
        svc.create_connection(
            ConnectionCreateRequest(
                provider_code="openai",
                connection_name="Test Enc",
                api_key="sk-test-1234",
                additional_config=raw_cfg,
                auto_discover=False,
            )
        )
    )
    assert created.additional_config["aws_secret_access_key"] == "***REDACTED***"
    assert created.additional_config["region"] == "us-east-1"
    stored = dao.get_connection(created.id)
    assert stored is not None
    assert str(stored.additional_config["aws_secret_access_key"]).startswith("enc::")

    updated = svc.update_connection(
        created.id,
        ConnectionUpdateRequest(additional_config={"region": "eu-west-1", "x-api-key": "new-sec"}),
    )
    assert updated.additional_config == {"region": "eu-west-1", "x-api-key": "***REDACTED***"}
    stored_after = dao.get_connection(created.id)
    assert stored_after is not None
    assert str(stored_after.additional_config["x-api-key"]).startswith("enc::")
