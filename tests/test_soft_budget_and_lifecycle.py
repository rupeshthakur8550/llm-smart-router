"""Soft budgets + admin reset, and request-lifecycle fixes (disconnect, expiry, streaming)."""

import asyncio
from collections.abc import AsyncIterator, Generator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from llm_playground.api.base import (
    BaseLLMProvider,
    ChatCompletionResult,
    DiscoveredModel,
    EmbeddingResult,
    ProviderError,
)
from llm_playground.config import Settings
from llm_playground.dao.base import CapabilityVerificationRecord, ConnectionRecord
from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database
from llm_playground.helpers.concurrency import ConcurrencyLimiter
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.security import CredentialCipher
from llm_playground.main import app
from llm_playground.routers.deps import (
    get_concurrency_limiter,
    get_dao,
    get_governance_service,
    get_inference_service,
)
from llm_playground.services.connection_service import ConnectionService
from llm_playground.services.governance_service import GovernanceService
from llm_playground.services.inference_service import InferenceService

_HI = [{"role": "user", "content": "hi"}]


class _Adapter(BaseLLMProvider):
    def __init__(self) -> None:
        self.calls = 0
        self.block: asyncio.Event | None = None
        self.started = asyncio.Event()
        self.stream_fail = False
        self.embedding_fail = False

    async def validate_connection(self) -> tuple[bool, str]:
        return True, "ok"

    async def list_models(self) -> list[DiscoveredModel]:
        return []

    async def verify_model(self, model_id: str) -> tuple[str, str | None]:
        return "VERIFIED", None

    async def chat_completion(self, *, model, messages, temperature=0.7, max_tokens=None):  # type: ignore[no-untyped-def]
        self.calls += 1
        self.started.set()
        if self.block is not None:
            await self.block.wait()
        return ChatCompletionResult(
            id="c", model=model, content="ok", prompt_tokens=4, completion_tokens=5, total_tokens=9
        )

    async def stream_completion(  # type: ignore[no-untyped-def]
        self, *, model, messages, temperature=0.7, max_tokens=None
    ) -> AsyncIterator[str]:
        yield "partial "
        if self.stream_fail:
            raise ProviderError("boom", status_code=503, code="UPSTREAM_UNAVAILABLE")
        yield "done"

    async def create_embeddings(self, *, model, inputs):  # type: ignore[no-untyped-def]
        self.calls += 1
        if self.embedding_fail:
            raise ProviderError("timeout", status_code=504, code="UPSTREAM_UNAVAILABLE")
        return EmbeddingResult(
            model=model,
            embeddings=[[0.1, 0.2] for _ in inputs],
            prompt_tokens=3,
            total_tokens=3,
        )


@pytest.fixture
def env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[tuple[TestClient, SqliteDAO, _Adapter], None, None]:
    db = Database(str(tmp_path / "soft.db"))
    dao = SqliteDAO(db)
    settings = Settings(openai_api_key="sk-test", key_hash_pepper="pepper")
    conn_service = ConnectionService(dao=dao, cipher=CredentialCipher("s"), settings=settings)
    inf = InferenceService(dao=dao, connection_service=conn_service, settings=settings)
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="pepper")
    adapter = _Adapter()
    monkeypatch.setattr(
        "llm_playground.services.inference_service.create_provider_adapter",
        lambda **kwargs: adapter,
    )
    app.dependency_overrides[get_dao] = lambda: dao
    app.dependency_overrides[get_governance_service] = lambda: gov
    app.dependency_overrides[get_inference_service] = lambda: inf
    app.dependency_overrides[get_concurrency_limiter] = lambda: ConcurrencyLimiter()
    try:
        yield TestClient(app), dao, adapter
    finally:
        app.dependency_overrides.clear()
        db.close()


def _key(client: TestClient, **limits: object) -> tuple[str, str]:
    resp = client.post("/api/v1/keys", json={"name": "k", **limits})
    assert resp.status_code == 201
    return resp.json()["api_key"], resp.json()["id"]


def _chat(client: TestClient, raw_key: str, user: str = "alice", **extra: object) -> httpx.Response:
    return client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}", "X-User-ID": user},
        json={"model": "gpt-4o-mini", "messages": _HI, **extra},
    )


def test_last_request_finishes_then_next_is_blocked_until_admin_reset(
    env: tuple[TestClient, SqliteDAO, _Adapter],
) -> None:
    client, _, adapter = env
    raw_key, key_id = _key(client, max_tokens_budget=10)

    assert _chat(client, raw_key).status_code == 200  # 9 of 10 used
    # Only 1 token of headroom left: still admitted and allowed to finish (overruns to 18)
    assert _chat(client, raw_key).status_code == 200
    assert client.get(f"/api/v1/keys/{key_id}").json()["tokens_used"] == 18

    blocked = _chat(client, raw_key)
    assert blocked.status_code == 429
    assert "Contact your administrator to reset usage" in blocked.json()["detail"]
    assert adapter.calls == 2  # refused before any upstream call

    reset = client.post(f"/api/v1/keys/{key_id}/reset-usage")
    assert reset.status_code == 200
    assert reset.json()["tokens_used"] == 0
    assert _chat(client, raw_key).status_code == 200
    actions = [e["action"] for e in client.get("/api/v1/audit-events").json()]
    assert "virtual_key.usage_reset" in actions


def test_reset_also_clears_per_user_budget(env: tuple[TestClient, SqliteDAO, _Adapter]) -> None:
    client, _, _ = env
    raw_key, key_id = _key(client, per_user_token_budget=5)
    assert _chat(client, raw_key, user="bob").status_code == 200  # 9 > 5: finished anyway
    assert _chat(client, raw_key, user="bob").status_code == 429
    assert _chat(client, raw_key, user="eve").status_code == 200  # other users unaffected
    client.post(f"/api/v1/keys/{key_id}/reset-usage")
    assert _chat(client, raw_key, user="bob").status_code == 200


def test_client_disconnect_preserves_uncertain_reservation(
    env: tuple[TestClient, SqliteDAO, _Adapter],
) -> None:
    client, dao, adapter = env
    raw_key, key_id = _key(client, max_tokens_budget=1000)

    async def _disconnect_mid_request() -> None:
        adapter.block = asyncio.Event()
        adapter.started = asyncio.Event()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as ac:
            task = asyncio.create_task(
                ac.post(
                    "/v1/chat/completions",
                    headers={"Authorization": f"Bearer {raw_key}"},
                    json={"model": "gpt-4o-mini", "messages": _HI},
                )
            )
            await adapter.started.wait()  # upstream call is in flight
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(_disconnect_mid_request())
    key = dao.get_virtual_key(__import__("uuid").UUID(key_id))
    assert key is not None
    assert key.reserved_tokens > 0
    row = dao._db.conn.execute(
        "SELECT status FROM usage_reservations WHERE virtual_key_id = ?",
        (key_id,),
    ).fetchone()
    assert row is not None and row["status"] == "UNCERTAIN"


def test_settling_an_expired_reservation_does_not_free_others(tmp_path: Path) -> None:
    dao = SqliteDAO(Database(str(tmp_path / "exp.db")))
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="p")
    from llm_playground.schemas.keys import VirtualKeyCreateRequest

    created = gov.create_key(VirtualKeyCreateRequest(name="k", max_tokens_budget=1000))
    stale = dao.reserve_budget(created.id, 0, reserve_tokens=100, ttl_seconds=-1)
    assert dao.expire_stale_reservations() == 1
    live = dao.reserve_budget(created.id, 0, reserve_tokens=50)
    assert live is not None

    # The slow request behind `stale` finally settles: it must not give back 100 tokens
    # that the sweeper already returned, which would erase `live`'s reservation.
    record = gov.authenticate_key(created.api_key)
    gov.settle_usage(
        record=record,
        user_id="u",
        model="gpt-4o-mini",
        provider_code="openai",
        prompt_tokens=5,
        completion_tokens=5,
        total_tokens=10,
        reserved_micro_usd=0,
        reserved_tokens=100,
        reservation_id=stale,
    )
    key = dao.get_virtual_key(created.id)
    assert key is not None
    assert key.reserved_tokens == 50
    assert key.tokens_used == 10


def test_stream_provider_error_emits_event_and_preserves_uncertain_billing(
    env: tuple[TestClient, SqliteDAO, _Adapter],
) -> None:
    client, dao, adapter = env
    raw_key, key_id = _key(client, max_tokens_budget=1000)
    adapter.stream_fail = True
    resp = _chat(client, raw_key, stream=True)
    assert resp.status_code == 200
    assert "UPSTREAM_UNAVAILABLE" in resp.text
    assert "[DONE]" not in resp.text
    logs = dao.list_usage_logs(__import__("uuid").UUID(key_id))
    assert logs == []
    row = dao._db.conn.execute(
        "SELECT status FROM usage_reservations WHERE virtual_key_id = ?",
        (key_id,),
    ).fetchone()
    assert row is not None and row["status"] == "UNCERTAIN"


def test_stream_estimates_generated_content_without_sse_framing(
    env: tuple[TestClient, SqliteDAO, _Adapter],
) -> None:
    client, dao, _ = env
    raw_key, key_id = _key(client, max_tokens_budget=1000)
    response = _chat(client, raw_key, stream=True)
    assert response.status_code == 200
    assert response.headers["X-Usage-Source"] == "tokenizer_estimated"
    logs = dao.list_usage_logs(__import__("uuid").UUID(key_id))
    assert len(logs) == 1
    assert logs[0].completion_tokens == len("partial done") // 4


def test_embedding_failure_after_dispatch_preserves_unknown_billing(
    env: tuple[TestClient, SqliteDAO, _Adapter],
) -> None:
    client, dao, adapter = env
    raw_key, key_id = _key(client, max_tokens_budget=1000)
    now = datetime.now(UTC)
    conn = ConnectionRecord(
        id=uuid4(),
        provider_code="openai",
        connection_name="embedding",
        base_url="https://api.example.com/v1",
        encrypted_api_key="test",
        masked_api_key="test",
        additional_config={},
        connection_status="connected",
        last_verified_at=now,
        created_at=now,
        updated_at=now,
    )
    dao.add_connection(conn)
    dao.upsert_models(
        conn,
        [
            DiscoveredModel(
                model_id="text-embedding-3-small",
                display_name="text-embedding-3-small",
                model_type="embedding",
                capabilities={"embeddings": True},
            )
        ],
    )
    dao.update_model_access_status(conn.id, "text-embedding-3-small", "VERIFIED")
    dao.upsert_capability_verification(
        CapabilityVerificationRecord(
            id=uuid4(),
            connection_id=conn.id,
            connection_version=conn.connection_version,
            model_id="text-embedding-3-small",
            capability="embeddings",
            status="VERIFIED",
            verified_at=now,
            expires_at=None,
        )
    )
    service = app.dependency_overrides[get_inference_service]()
    service._connection_service.get_adapter_for_record = lambda _: adapter
    adapter.embedding_fail = True
    response = client.post(
        "/v1/embeddings",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={"model": "text-embedding-3-small", "input": "hello"},
    )
    assert response.status_code == 504, response.text
    assert adapter.calls == 1
    key = dao.get_virtual_key(__import__("uuid").UUID(key_id))
    assert key is not None and key.reserved_tokens > 0
    status = dao._db.conn.execute(
        "SELECT status FROM usage_reservations WHERE virtual_key_id = ?", (key_id,)
    ).fetchone()
    assert status is not None and status["status"] == "UNCERTAIN"


def test_explicit_unknown_model_is_404_not_sent_to_first_connection(
    env: tuple[TestClient, SqliteDAO, _Adapter],
) -> None:
    client, dao, adapter = env
    now = datetime.now(UTC)
    dao.add_connection(
        ConnectionRecord(
            id=uuid4(),
            tenant_id="default",
            provider_code="anthropic",
            connection_name="Anthropic",
            base_url="https://api.anthropic.com",
            encrypted_api_key="",
            masked_api_key="****",
            additional_config={},
            connection_status="connected",
            last_verified_at=now,
            created_at=now,
            updated_at=now,
        )
    )
    resp = client.post(
        "/v1/chat/completions",
        json={"model": "gpt-4o-mini", "messages": _HI},
    )
    assert resp.status_code == 404
    assert adapter.calls == 0


def test_low_balance_allows_one_session_first_come_runs_to_end(
    env: tuple[TestClient, SqliteDAO, _Adapter],
) -> None:
    client, _, adapter = env
    raw_key, key_id = _key(client, max_tokens_budget=100)
    for _ in range(10):  # 10 x 9 tokens = 90 used -> only 10% left
        assert _chat(client, raw_key).status_code == 200

    async def _two_sessions_at_once() -> tuple[httpx.Response, httpx.Response]:
        adapter.block = asyncio.Event()
        adapter.started = asyncio.Event()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as ac:
            headers = {"Authorization": f"Bearer {raw_key}"}
            body = {"model": "gpt-4o-mini", "messages": _HI}
            first = asyncio.create_task(ac.post("/v1/chat/completions", headers=headers, json=body))
            await adapter.started.wait()  # first session is in flight
            try:
                # Must be refused immediately; if it were admitted it would wait on the
                # blocked adapter, so time out instead of hanging the suite.
                second = await asyncio.wait_for(
                    ac.post("/v1/chat/completions", headers=headers, json=body), timeout=5
                )
            finally:
                adapter.block.set()  # let the first session finish
            return await first, second

    first, second = asyncio.run(_two_sessions_at_once())
    adapter.block = None
    assert second.status_code == 429
    assert "only one session can run at a time" in second.json()["detail"]
    assert second.headers["Retry-After"] == "5"
    assert first.status_code == 200  # first come ran to the end
    assert client.get(f"/api/v1/keys/{key_id}").json()["tokens_used"] == 99

    # 1 token left and nothing in flight: the next session is admitted and finishes (108)
    assert _chat(client, raw_key).status_code == 200
    blocked = _chat(client, raw_key)
    assert blocked.status_code == 429
    assert "Contact your administrator to reset usage" in blocked.json()["detail"]


def test_low_balance_rule_applies_per_user_budget(tmp_path: Path) -> None:
    dao = SqliteDAO(Database(str(tmp_path / "lowuser.db")))
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="p")
    from llm_playground.schemas.keys import VirtualKeyCreateRequest

    created = gov.create_key(VirtualKeyCreateRequest(name="k", per_user_token_budget=100))
    record = gov.authenticate_key(created.api_key)
    gov.settle_usage(
        record=record,
        user_id="ann",
        model="gpt-4o-mini",
        provider_code="openai",
        prompt_tokens=45,
        completion_tokens=45,
        total_tokens=95,
        reserved_micro_usd=0,
    )
    # ann has 5 of 100 left (low zone). A 2-token reservation still leaves headroom (3),
    # so only the one-session rule can refuse her second concurrent request.
    first = dao.reserve_budget(created.id, 0, reserve_tokens=2, user_id="ann")
    assert first is not None
    assert dao.reserve_budget(created.id, 0, reserve_tokens=2, user_id="ann") is None
    assert dao.reserve_budget(created.id, 0, reserve_tokens=10, user_id="ben") is not None
    dao.release_reservation(created.id, 0, reserve_tokens=2, reservation_id=first)
    assert dao.reserve_budget(created.id, 0, reserve_tokens=10, user_id="ann") is not None
