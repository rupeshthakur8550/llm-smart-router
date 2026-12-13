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
from llm_playground.helpers.security import CredentialCipher
from llm_playground.main import app
from llm_playground.routers.deps import get_inference_service
from llm_playground.services.connection_service import ConnectionService
from llm_playground.services.inference_service import InferenceService


class _FakeInferenceAdapter(BaseLLMProvider):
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
def inference_client(monkeypatch: pytest.MonkeyPatch) -> Generator[TestClient, None, None]:
    dao = InMemoryDAO()
    cipher = CredentialCipher("test-secret")
    settings = Settings(
        openai_api_key="sk-fake-env-key", openai_base_url="https://api.openai.com/v1"
    )
    conn_service = ConnectionService(dao=dao, cipher=cipher, settings=settings)
    inf_service = InferenceService(dao=dao, connection_service=conn_service, settings=settings)

    monkeypatch.setattr(
        "llm_playground.services.inference_service.create_provider_adapter",
        lambda **kwargs: _FakeInferenceAdapter(),
    )

    app.dependency_overrides[get_inference_service] = lambda: inf_service
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def test_unified_chat_completions(inference_client: TestClient) -> None:
    response = inference_client.post(
        "/v1/chat/completions",
        json={
            "model": "gpt-4o-mini",
            "messages": [{"role": "user", "content": "Hi"}],
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data["object"] == "chat.completion"
    assert data["choices"][0]["message"]["content"] == "Hello from fake adapter"
    assert data["usage"]["total_tokens"] == 9


def test_unified_chat_completions_streaming(inference_client: TestClient) -> None:
    response = inference_client.post(
        "/v1/chat/completions",
        json={
            "model": "gpt-4o-mini",
            "messages": [{"role": "user", "content": "Hi"}],
            "stream": True,
        },
    )
    assert response.status_code == 200
    assert "text/event-stream" in response.headers["content-type"]
    assert "Hello " in response.text
    assert "data: [DONE]" in response.text


def test_unified_embeddings(inference_client: TestClient) -> None:
    response = inference_client.post(
        "/v1/embeddings",
        json={"model": "text-embedding-3-small", "input": ["hello", "world"]},
    )
    assert response.status_code == 200
    data = response.json()
    assert len(data["data"]) == 2
    assert data["data"][0]["embedding"] == [0.1, 0.2, 0.3]


def test_chat_completions_rejects_empty_messages(inference_client: TestClient) -> None:
    response = inference_client.post(
        "/v1/chat/completions",
        json={"model": "gpt-4o-mini", "messages": []},
    )
    assert response.status_code == 422
