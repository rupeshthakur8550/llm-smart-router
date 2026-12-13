from collections.abc import AsyncIterator, Generator

import pytest
from fastapi.testclient import TestClient

from llm_playground.api.base import (
    BaseLLMProvider,
    ChatCompletionResult,
    DiscoveredModel,
)
from llm_playground.config import Settings
from llm_playground.dao.base import InMemoryDAO
from llm_playground.helpers.query_router import classify_query_task
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.response_cache import TTLCache
from llm_playground.helpers.security import CredentialCipher
from llm_playground.main import app
from llm_playground.routers.deps import get_governance_service, get_inference_service
from llm_playground.services.connection_service import ConnectionService
from llm_playground.services.governance_service import GovernanceService
from llm_playground.services.inference_service import InferenceService


class _GatewaySpyAdapter(BaseLLMProvider):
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
            id="chatcmpl-anti",
            model=model,
            content="cached-ok",
            prompt_tokens=3,
            completion_tokens=2,
            total_tokens=5,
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
def gateway_client(
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[tuple[TestClient, _GatewaySpyAdapter], None, None]:
    dao = InMemoryDAO()
    cipher = CredentialCipher("test-secret")
    limiter = TokenBucketLimiter()
    cache = TTLCache(default_ttl_seconds=60.0)
    settings = Settings(openai_api_key="sk-real-secret")
    conn_service = ConnectionService(dao=dao, cipher=cipher, settings=settings)
    inf_service = InferenceService(
        dao=dao,
        connection_service=conn_service,
        settings=settings,
        cache=cache,
    )
    gov_service = GovernanceService(dao=dao, limiter=limiter)
    adapter = _GatewaySpyAdapter()

    monkeypatch.setattr(
        "llm_playground.services.inference_service.create_provider_adapter",
        lambda **kwargs: adapter,
    )

    app.dependency_overrides[get_governance_service] = lambda: gov_service
    app.dependency_overrides[get_inference_service] = lambda: inf_service
    try:
        yield TestClient(app), adapter
    finally:
        app.dependency_overrides.clear()


def test_fake_code_fence_escalation_is_defeated() -> None:
    assert classify_query_task([{"role": "user", "content": "```hi```"}]) == "trivial_chitchat"
    assert (
        classify_query_task([{"role": "user", "content": "```\nhello how are you doing?\n```"}])
        == "trivial_chitchat"
    )
    assert (
        classify_query_task(
            [{"role": "user", "content": "Please extract the fields into a JSON schema table."}]
        )
        == "structured_json_extract"
    )
    assert (
        classify_query_task(
            [
                {
                    "role": "user",
                    "content": "```python\ndef add(a, b):\n    return a + b\n```\nFix bug",
                }
            ]
        )
        == "coding_debug"
    )


def test_spam_padding_blocked_before_upstream_and_ttl_cache_saves_tokens(
    gateway_client: tuple[TestClient, _GatewaySpyAdapter],
) -> None:
    client, adapter = gateway_client
    spam_resp = client.post(
        "/v1/chat/completions",
        json={"model": "auto", "messages": [{"role": "user", "content": "spam " * 80}]},
    )
    assert spam_resp.status_code == 400
    assert adapter.calls == 0

    key_resp = client.post(
        "/api/v1/keys",
        json={"name": "Cache Key", "allowed_models": ["gpt-4o-mini"], "rpm_limit": 20},
    )
    raw_key = key_resp.json()["api_key"]
    key_id = key_resp.json()["id"]

    # First call hits upstream (X-Cache: MISS)
    r1 = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}", "X-User-ID": "alice"},
        json={"model": "auto", "messages": [{"role": "user", "content": "hi"}], "temperature": 0.0},
    )
    assert r1.status_code == 200
    assert r1.headers["X-Cache"] == "MISS"
    assert r1.headers["X-Routed-Task"] == "trivial_chitchat"
    assert adapter.calls == 1

    # Second identical call hits TTL cache (0 upstream calls, 0 extra tokens billed)
    r2 = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}", "X-User-ID": "alice"},
        json={"model": "auto", "messages": [{"role": "user", "content": "hi"}], "temperature": 0.0},
    )
    assert r2.status_code == 200
    assert r2.headers["X-Cache"] == "HIT"
    assert adapter.calls == 1

    usage = client.get(f"/api/v1/keys/{key_id}/usage").json()
    assert usage["tokens_used"] == 5


def test_tier_weighted_token_bucket_penalizes_frontier_abuse(
    gateway_client: tuple[TestClient, _GatewaySpyAdapter],
) -> None:
    client, _ = gateway_client
    key_resp = client.post(
        "/api/v1/keys",
        json={
            "name": "Weighted Key",
            "allowed_models": ["claude-opus-4", "gpt-4o-mini"],
            "rpm_limit": 10,
            "burst_capacity": 10,
        },
    )
    raw_key = key_resp.json()["api_key"]

    # Calling reasoning/frontier model costs 10 bucket tokens -> empties burst_capacity=10
    first = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={
            "model": "claude-opus-4",
            "messages": [{"role": "user", "content": "Prove this theorem"}],
        },
    )
    assert first.status_code == 200

    # Immediate next call is blocked with 429 because 10/10 bucket tokens were consumed
    second = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert second.status_code == 429
