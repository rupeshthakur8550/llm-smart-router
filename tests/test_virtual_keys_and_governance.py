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
from llm_playground.helpers.query_router import classify_query_tier, select_model_for_tier
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.security import CredentialCipher
from llm_playground.main import app
from llm_playground.routers.deps import get_governance_service, get_inference_service
from llm_playground.services.connection_service import ConnectionService
from llm_playground.services.governance_service import GovernanceService
from llm_playground.services.inference_service import InferenceService


class _CountingFakeAdapter(BaseLLMProvider):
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
            id="chatcmpl-gov",
            model=model,
            content="ok",
            prompt_tokens=4,
            completion_tokens=5,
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
        yield "ok"


@pytest.fixture
def gov_client(
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[tuple[TestClient, _CountingFakeAdapter], None, None]:
    dao = InMemoryDAO()
    cipher = CredentialCipher("test-secret")
    limiter = TokenBucketLimiter()
    settings = Settings(openai_api_key="sk-real-secret-never-exposed")
    conn_service = ConnectionService(dao=dao, cipher=cipher, settings=settings)
    inf_service = InferenceService(dao=dao, connection_service=conn_service, settings=settings)
    gov_service = GovernanceService(dao=dao, limiter=limiter)
    adapter = _CountingFakeAdapter()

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


def test_provider_allowlist_blocks_chat_and_embeddings_before_upstream(
    gov_client: tuple[TestClient, _CountingFakeAdapter],
) -> None:
    client, adapter = gov_client
    created = client.post(
        "/api/v1/keys",
        json={"name": "Anthropic only", "allowed_providers": ["anthropic"]},
    )
    assert created.status_code == 201
    headers = {"Authorization": f"Bearer {created.json()['api_key']}"}

    chat = client.post(
        "/v1/chat/completions",
        headers=headers,
        json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
    )
    embedding = client.post(
        "/v1/embeddings",
        headers=headers,
        json={"model": "text-embedding-3-small", "input": "hello"},
    )
    assert chat.status_code == 403
    assert embedding.status_code == 403
    assert adapter.calls == 0


def test_hard_token_budget_blocks_before_upstream_call(
    gov_client: tuple[TestClient, _CountingFakeAdapter],
) -> None:
    client, adapter = gov_client
    create_resp = client.post(
        "/api/v1/keys",
        json={
            "name": "Intern Key",
            "allowed_models": ["gpt-4o-mini"],
            "max_tokens_budget": 9,
        },
    )
    assert create_resp.status_code == 201
    data = create_resp.json()
    raw_key = data["api_key"]
    key_id = data["id"]
    assert raw_key.startswith("llmp_")

    # Listing keys never leaks the raw secret
    list_resp = client.get("/api/v1/keys")
    assert raw_key not in list_resp.text

    # Disallowed model is blocked with 403 without hitting upstream
    forbidden = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert forbidden.status_code == 403
    assert adapter.calls == 0

    # First allowed call consumes 9 tokens (budget=9)
    first = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}", "X-User-ID": "alice"},
        json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert first.status_code == 200
    assert adapter.calls == 1

    # Second call is hard-cut off BEFORE calling upstream
    blocked = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}", "X-User-ID": "alice"},
        json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi again"}]},
    )
    assert blocked.status_code == 429
    assert adapter.calls == 1

    usage = client.get(f"/api/v1/keys/{key_id}/usage").json()
    assert usage["tokens_used"] == 9
    assert usage["users"][0]["user_id"] == "alice"


def test_per_user_rate_limit_and_key_rotation_revocation(
    gov_client: tuple[TestClient, _CountingFakeAdapter],
) -> None:
    client, _ = gov_client
    create_resp = client.post(
        "/api/v1/keys",
        json={
            "name": "Team Key",
            "allowed_models": ["gpt-4o", "gpt-4o-mini"],
            "per_user_rpm_limit": 5,
        },
    )
    assert create_resp.status_code == 201
    key_id = create_resp.json()["id"]
    raw_key = create_resp.json()["api_key"]

    # User alice succeeds once (code tier costs 5 tokens), second call hits per-user rate limit
    r1 = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}", "X-User-ID": "alice"},
        json={
            "model": "auto",
            "messages": [
                {
                    "role": "user",
                    "content": ("```python\ndef add(a, b):\n    return a + b\n```\nFix bug"),
                }
            ],
        },
    )
    assert r1.status_code == 200
    assert r1.json()["model"] == "gpt-4o"

    r2 = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}", "X-User-ID": "alice"},
        json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert r2.status_code == 429
    assert "Retry-After" in r2.headers

    # User bob has an independent per-user bucket and routes complex code query to frontier
    r_bob = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}", "X-User-ID": "bob"},
        json={
            "model": "auto",
            "messages": [
                {
                    "role": "user",
                    "content": (
                        "```python\ndef solve(x):\n    return x * 2\n```\nRefactor and optimize"
                    ),
                }
            ],
        },
    )
    assert r_bob.status_code == 200
    assert r_bob.json()["model"] == "gpt-4o"

    # Rotate key: old key immediately rejected, new key works
    rot_resp = client.post(f"/api/v1/keys/{key_id}/rotate")
    assert rot_resp.status_code == 200
    new_key = rot_resp.json()["api_key"]
    assert new_key != raw_key

    old_attempt = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}", "X-User-ID": "charlie"},
        json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert old_attempt.status_code == 401

    new_attempt = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {new_key}", "X-User-ID": "charlie"},
        json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert new_attempt.status_code == 200

    # Submit revocation request with invalid/weak reason -> admin rejects -> key stays active
    req1 = client.post(
        f"/api/v1/keys/{key_id}/revoke-requests",
        json={"requested_by": "charlie", "reason": "testing revocation workflow"},
    )
    assert req1.status_code == 201
    req1_id = req1.json()["id"]
    assert req1.json()["status"] == "pending"

    pending_list = client.get("/api/v1/keys/revoke-requests?status=pending")
    assert pending_list.status_code == 200
    assert len(pending_list.json()) == 1

    reject_resp = client.post(
        f"/api/v1/keys/revoke-requests/{req1_id}/review",
        json={
            "decision": "reject",
            "reviewed_by": "admin@company.com",
            "review_notes": "Not a valid leak reason",
        },
    )
    assert reject_resp.status_code == 200
    assert reject_resp.json()["status"] == "rejected"

    # Key must still work after rejected revocation request
    still_active = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {new_key}", "X-User-ID": "dave"},
        json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert still_active.status_code == 200

    # Submit valid leak revocation request -> admin approves -> key is revoked
    req2 = client.post(
        f"/api/v1/keys/{key_id}/revoke-requests",
        json={"requested_by": "charlie", "reason": "Key accidentally committed to public repo"},
    )
    assert req2.status_code == 201
    req2_id = req2.json()["id"]

    approve_resp = client.post(
        f"/api/v1/keys/revoke-requests/{req2_id}/review",
        json={
            "decision": "approve",
            "reviewed_by": "admin@company.com",
            "review_notes": "Confirmed leak, revoking immediately",
        },
    )
    assert approve_resp.status_code == 200
    assert approve_resp.json()["status"] == "approved"

    # Re-reviewing an already reviewed request returns 409
    dup_review = client.post(
        f"/api/v1/keys/revoke-requests/{req2_id}/review",
        json={"decision": "reject", "reviewed_by": "admin@company.com"},
    )
    assert dup_review.status_code == 409

    revoked_attempt = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {new_key}", "X-User-ID": "charlie"},
        json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert revoked_attempt.status_code == 401


def test_long_plain_text_routes_to_balanced_not_frontier() -> None:
    long_paragraph = "Please summarize the following meeting notes clearly. " + ("word " * 400)
    assert classify_query_tier([{"role": "user", "content": "hi"}]) == "economy"
    assert classify_query_tier([{"role": "user", "content": long_paragraph}]) == "balanced"
    assert (
        classify_query_tier(
            [{"role": "user", "content": "Prove this theorem using differential equations."}]
        )
        == "reasoning"
    )
    assert (
        select_model_for_tier(
            tier="balanced",
            available_models=["claude-opus-4", "claude-sonnet-4", "gpt-4o-mini"],
            default_model="gpt-4o-mini",
        )
        == "claude-sonnet-4"
    )
