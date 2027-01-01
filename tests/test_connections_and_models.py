from collections.abc import AsyncIterator, Generator

import pytest
from fastapi.testclient import TestClient

from llm_playground.api.base import (
    BaseLLMProvider,
    ChatCompletionResult,
    DiscoveredModel,
    EmbeddingResult,
)
from llm_playground.config import Settings
from llm_playground.dao.base import InMemoryDAO
from llm_playground.helpers.security import CredentialCipher, SecurityError, validate_base_url
from llm_playground.main import app
from llm_playground.routers.deps import get_connection_service
from llm_playground.services.connection_service import ConnectionService


class FakeProviderAdapter(BaseLLMProvider):
    """Deterministic in-memory adapter for offline tests."""

    async def validate_connection(self) -> tuple[bool, str]:
        return True, "Connected successfully (2 models discovered)."

    async def list_models(self) -> list[DiscoveredModel]:
        return [
            DiscoveredModel(model_id="gpt-4o-mini", display_name="gpt-4o-mini", owned_by="openai"),
            DiscoveredModel(model_id="gpt-4o", display_name="gpt-4o", owned_by="openai"),
        ]

    async def verify_model(self, model_id: str) -> tuple[str, str | None]:
        if model_id == "gpt-4o":
            return "ACCESS_DENIED", "No permission"
        return "VERIFIED", None

    async def chat_completion(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        temperature: float = 0.7,
        max_tokens: int | None = None,
    ) -> ChatCompletionResult:
        return ChatCompletionResult(
            id="chatcmpl-test",
            model=model,
            content="Hello from fake adapter",
            prompt_tokens=5,
            completion_tokens=4,
            total_tokens=9,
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
        yield "world"

    async def create_embeddings(self, *, model: str, inputs: list[str]) -> EmbeddingResult:
        return EmbeddingResult(
            model=model,
            embeddings=[[0.1, 0.2, 0.3] for _ in inputs],
            prompt_tokens=3,
            total_tokens=3,
        )


@pytest.fixture
def isolated_client(monkeypatch: pytest.MonkeyPatch) -> Generator[TestClient, None, None]:
    dao = InMemoryDAO()
    cipher = CredentialCipher("test-secret")
    settings = Settings(allow_private_base_urls=True)
    service = ConnectionService(dao=dao, cipher=cipher, settings=settings)

    monkeypatch.setattr(
        "llm_playground.services.connection_service.create_provider_adapter",
        lambda **kwargs: FakeProviderAdapter(),
    )

    app.dependency_overrides[get_connection_service] = lambda: service
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def test_validate_and_crud_connection_masks_api_key(isolated_client: TestClient) -> None:
    secret_key = "sk-test-1234567890abcdef"
    val_resp = isolated_client.post(
        "/api/v1/connections/validate",
        json={"provider_code": "openai", "api_key": secret_key},
    )
    assert val_resp.status_code == 200
    assert val_resp.json()["valid"] is True

    create_resp = isolated_client.post(
        "/api/v1/connections",
        json={
            "provider_code": "openai",
            "connection_name": "Primary OpenAI",
            "api_key": secret_key,
            "auto_discover": True,
        },
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    conn_id = created["id"]
    assert created["connection_status"] == "connected"
    assert secret_key not in str(created)
    assert created["masked_api_key"].startswith("sk-t")
    assert created["masked_api_key"].endswith("cdef")

    list_resp = isolated_client.get("/api/v1/connections")
    assert list_resp.status_code == 200
    assert len(list_resp.json()) == 1
    assert secret_key not in list_resp.text

    models_resp = isolated_client.get(f"/api/v1/connections/{conn_id}/models")
    assert models_resp.status_code == 200
    assert len(models_resp.json()) == 2

    test_resp = isolated_client.post(
        f"/api/v1/connections/{conn_id}/models/test",
        json={"model_id": "gpt-4o-mini"},
    )
    assert test_resp.status_code == 200
    assert test_resp.json()["access_status"] == "VERIFIED"
    missing_probe = isolated_client.post(
        f"/api/v1/connections/{conn_id}/models/test",
        json={"model_id": "not-discovered"},
    )
    assert missing_probe.status_code == 404

    summary_resp = isolated_client.get("/api/v1/models/summary")
    assert summary_resp.status_code == 200
    summary = summary_resp.json()
    assert summary["total_connections"] == 1
    assert summary["active_connections"] == 1
    assert summary["total_discovered_models"] == 2
    assert summary["total_verified_models"] == 1
    assert summary["total_unverified_models"] == 1

    patch_resp = isolated_client.patch(
        f"/api/v1/connections/{conn_id}",
        json={"connection_name": "Renamed OpenAI"},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["connection_name"] == "Renamed OpenAI"

    del_resp = isolated_client.delete(f"/api/v1/connections/{conn_id}")
    assert del_resp.status_code == 204
    assert isolated_client.get(f"/api/v1/connections/{conn_id}").status_code == 404


def test_ssrf_blocks_private_urls_when_disallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    import socket

    with pytest.raises(SecurityError):
        validate_base_url("http://localhost:11434/v1", allow_private=False)

    with pytest.raises(SecurityError):
        validate_base_url("https://127.0.0.1/v1", allow_private=False)

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))],
    )
    assert (
        validate_base_url("https://api.openai.com/v1/", allow_private=False)
        == "https://api.openai.com/v1"
    )
