from llm_playground.intelligence import (
    CandidateMetrics,
    RoutingWeights,
    rank_model_candidates,
    rewrite_query_adaptively,
)


def test_two_stage_model_ranker_enforces_quality_floor_and_cost_latency() -> None:
    # Economy tier: gpt-4o-mini meets the 0.70 quality floor and beats gpt-4o on cost/latency
    economy_ranked = rank_model_candidates(
        tier="economy",
        candidates=[
            CandidateMetrics(model_id="gpt-4o", last_test_latency_ms=250),
            CandidateMetrics(model_id="gpt-4o-mini", last_test_latency_ms=80),
        ],
    )
    assert economy_ranked[0].model_id == "gpt-4o-mini"
    assert economy_ranked[0].meets_quality_floor is True

    # Reasoning tier with strict floor: claude-opus-4 (0.95) beats mini (0.70)
    reasoning_ranked = rank_model_candidates(
        tier="reasoning",
        candidates=[
            CandidateMetrics(model_id="gpt-4o-mini", last_test_latency_ms=60),
            CandidateMetrics(model_id="claude-opus-4", last_test_latency_ms=300),
        ],
        weights=RoutingWeights(min_quality_score=0.80),
    )
    assert reasoning_ranked[0].model_id == "claude-opus-4"
    assert reasoning_ranked[0].meets_quality_floor is True
    assert reasoning_ranked[1].meets_quality_floor is False


def test_two_stage_model_ranker_penalizes_open_circuit() -> None:
    ranked = rank_model_candidates(
        tier="balanced",
        candidates=[
            CandidateMetrics(model_id="gpt-4o", last_test_latency_ms=50, circuit_state="OPEN"),
            CandidateMetrics(
                model_id="gpt-4o-mini", last_test_latency_ms=80, circuit_state="CLOSED"
            ),
        ],
    )
    assert ranked[0].model_id == "gpt-4o-mini"


def test_adaptive_query_rewriter_skips_code_sql_json_and_exact_constraints() -> None:
    for content in (
        "hi",
        "```python\nprint('hello')\n```",
        "SELECT id, email FROM users WHERE active = 1;",
        '{"name": "Alice", "role": "Engineer"}',
        "Please translate this paragraph verbatim into Spanish.",
    ):
        res = rewrite_query_adaptively([{"role": "user", "content": content}])
        assert res.rewritten is False
        assert res.messages[0]["content"] == content


def test_adaptive_query_rewriter_normalizes_noisy_prompt_and_keeps_untrusted_role() -> None:
    res = rewrite_query_adaptively(
        [
            {"role": "system", "content": "Caller system"},
            {
                "role": "user",
                "content": "Hi there,   could you please   explain   rate limiting in FastAPI?",
            },
        ]
    )
    assert res.rewritten is True
    assert res.messages[0] == {"role": "system", "content": "Caller system"}
    assert res.messages[1]["role"] == "user"
    assert res.messages[1]["content"] == "Explain rate limiting in FastAPI?"


def test_provider_connection_reranker_prefers_healthy_low_latency_connection() -> None:
    from uuid import uuid4

    from llm_playground.intelligence import ConnectionCandidate, rank_provider_connections

    c_open = uuid4()
    c_slow = uuid4()
    c_fast = uuid4()
    ranked = rank_provider_connections(
        [
            ConnectionCandidate(
                connection_id=c_open,
                provider_code="openai",
                last_test_latency_ms=20,
                circuit_state="OPEN",
            ),
            ConnectionCandidate(
                connection_id=c_slow,
                provider_code="openai",
                last_test_latency_ms=400,
                circuit_state="CLOSED",
            ),
            ConnectionCandidate(
                connection_id=c_fast,
                provider_code="openai",
                last_test_latency_ms=45,
                circuit_state="CLOSED",
            ),
        ]
    )
    assert [r.connection_id for r in ranked] == [c_fast, c_slow, c_open]


def test_bounded_pre_stream_fallback_retries_503_but_not_401(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import asyncio
    from datetime import UTC, datetime
    from uuid import uuid4

    import pytest
    from fastapi import HTTPException

    from llm_playground.api.base import (
        BaseLLMProvider,
        ChatCompletionResult,
        DiscoveredModel,
        ProviderError,
    )
    from llm_playground.config import Settings
    from llm_playground.dao.base import ConnectionRecord, InMemoryDAO
    from llm_playground.helpers.security import CredentialCipher
    from llm_playground.schemas.completions import ChatCompletionRequest, ChatMessage
    from llm_playground.services.connection_service import ConnectionService
    from llm_playground.services.inference_service import InferenceService

    class _Adapter(BaseLLMProvider):
        def __init__(self, mode: str) -> None:
            self._mode = mode

        async def validate_connection(self) -> tuple[bool, str]:
            return True, "ok"

        async def list_models(self) -> list[DiscoveredModel]:
            return []

        async def verify_model(self, model_id: str) -> tuple[str, str | None]:
            return "VERIFIED", None

        async def chat_completion(self, *, model, messages, temperature=0.7, max_tokens=None):  # type: ignore[no-untyped-def]
            if self._mode == "503":
                raise ProviderError("upstream down", status_code=503, code="UNAVAILABLE")
            if self._mode == "401":
                raise ProviderError("bad key", status_code=401, code="AUTHENTICATION_FAILED")
            if self._mode == "bad_response":
                raise ProviderError(
                    "oversized response", status_code=502, code="BAD_UPSTREAM_RESPONSE"
                )
            return ChatCompletionResult(
                id="c-fb",
                model=model,
                content="fallback ok",
                finish_reason="stop",
                prompt_tokens=4,
                completion_tokens=2,
                total_tokens=6,
            )

        async def stream_completion(self, *, model, messages, temperature=0.7, max_tokens=None):  # type: ignore[no-untyped-def]
            yield "ok"

        async def create_embeddings(self, *, model, inputs):  # type: ignore[no-untyped-def]
            raise NotImplementedError

    dao = InMemoryDAO()
    now = datetime.now(UTC)
    cipher = CredentialCipher("s")
    conn_id = uuid4()
    conn_rec = ConnectionRecord(
        id=conn_id,
        tenant_id="default",
        provider_code="openai",
        connection_name="Primary",
        base_url="https://api.openai.com/v1",
        encrypted_api_key=cipher.encrypt("sk-1"),
        masked_api_key="sk-...1",
        additional_config={},
        connection_status="connected",
        last_verified_at=now,
        created_at=now,
        updated_at=now,
    )
    dao.add_connection(conn_rec)
    dao.upsert_models(
        conn_rec,
        [
            DiscoveredModel(model_id="gpt-4o-mini", display_name="mini"),
            DiscoveredModel(model_id="gpt-4o", display_name="4o"),
        ],
    )
    dao.update_model_access_status(conn_id, "gpt-4o-mini", "VERIFIED", latency_ms=50)
    dao.update_model_access_status(conn_id, "gpt-4o", "VERIFIED", latency_ms=90)

    settings = Settings(_env_file=None)
    conn_svc = ConnectionService(dao=dao, cipher=cipher, settings=settings)
    inf = InferenceService(dao=dao, connection_service=conn_svc, settings=settings)

    # Cost-safe fallback guard: cheaper gpt-4o-mini must NOT fall back to pricier gpt-4o
    mini_decision = inf.resolve_route_decision(
        requested_model="auto",
        messages=[{"role": "user", "content": "hi"}],
        tenant_id="default",
    )
    assert mini_decision.model == "gpt-4o-mini"
    assert mini_decision.fallbacks == ()

    # Quality profile picks gpt-4o (pricier) and attaches cheaper gpt-4o-mini as safe fallback
    decision = inf.resolve_route_decision(
        requested_model="auto",
        messages=[{"role": "user", "content": "Explain caching"}],
        tenant_id="default",
        routing_profile="quality",
    )
    assert decision.model == "gpt-4o"
    assert len(decision.fallbacks) == 1
    assert decision.fallbacks[0].model == "gpt-4o-mini"

    calls: list[str] = []

    def _adapter_for(dec, *, tenant_id: str):  # type: ignore[no-untyped-def]
        calls.append(dec.model)
        return _Adapter("503" if dec.model == "gpt-4o" else "ok")

    monkeypatch.setattr(inf, "_adapter_for_decision", _adapter_for)
    req = ChatCompletionRequest(model="auto", messages=[ChatMessage(role="user", content="hi")])
    resp, _ = asyncio.run(
        inf.execute_chat_completion(
            req,
            target_model=decision.model,
            cache_key="",
            tenant_id="default",
            allowed_providers=None,
            messages=[{"role": "user", "content": "hi"}],
            max_tokens=50,
            decision=decision,
        )
    )
    assert resp.model == "gpt-4o-mini"
    assert calls == ["gpt-4o", "gpt-4o-mini"]

    # Non-retryable 401 must NOT trigger fallback
    calls.clear()
    monkeypatch.setattr(inf, "_adapter_for_decision", lambda dec, *, tenant_id: _Adapter("401"))
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(
            inf.execute_chat_completion(
                req,
                target_model=decision.model,
                cache_key="",
                tenant_id="default",
                allowed_providers=None,
                messages=[{"role": "user", "content": "hi"}],
                max_tokens=50,
                decision=decision,
            )
        )
    assert exc_info.value.status_code == 401

    # A malformed or oversized response may already have been billed: no fallback.
    calls.clear()

    def _bad_adapter(dec, *, tenant_id: str):  # type: ignore[no-untyped-def]
        calls.append(dec.model)
        return _Adapter("bad_response")

    monkeypatch.setattr(inf, "_adapter_for_decision", _bad_adapter)
    with pytest.raises(HTTPException) as bad_response:
        asyncio.run(
            inf.execute_chat_completion(
                req,
                target_model=decision.model,
                cache_key="",
                tenant_id="default",
                allowed_providers=None,
                messages=[{"role": "user", "content": "hi"}],
                max_tokens=50,
                decision=decision,
            )
        )
    assert bad_response.value.status_code == 502
    assert calls == ["gpt-4o"]


def test_adaptive_routing_profiles_fast_quality_and_private() -> None:
    from datetime import UTC, datetime
    from uuid import uuid4

    import pytest
    from fastapi import HTTPException

    from llm_playground.api.base import DiscoveredModel
    from llm_playground.config import Settings
    from llm_playground.dao.base import ConnectionRecord, InMemoryDAO
    from llm_playground.helpers.security import CredentialCipher
    from llm_playground.services.connection_service import ConnectionService
    from llm_playground.services.inference_service import InferenceService

    dao = InMemoryDAO()
    now = datetime.now(UTC)
    cipher = CredentialCipher("s")

    cloud_id = uuid4()
    cloud_conn = ConnectionRecord(
        id=cloud_id,
        tenant_id="default",
        provider_code="openai",
        connection_name="OpenAI",
        base_url="https://api.openai.com/v1",
        encrypted_api_key=cipher.encrypt("sk-1"),
        masked_api_key="sk-...1",
        additional_config={},
        connection_status="connected",
        last_verified_at=now,
        created_at=now,
        updated_at=now,
    )
    dao.add_connection(cloud_conn)
    dao.upsert_models(
        cloud_conn,
        [
            DiscoveredModel(model_id="gpt-4o-mini", display_name="mini"),
            DiscoveredModel(model_id="claude-opus-4", display_name="opus"),
        ],
    )
    dao.update_model_access_status(cloud_id, "gpt-4o-mini", "VERIFIED", latency_ms=40)
    dao.update_model_access_status(cloud_id, "claude-opus-4", "VERIFIED", latency_ms=300)

    local_id = uuid4()
    local_conn = ConnectionRecord(
        id=local_id,
        tenant_id="default",
        provider_code="ollama",
        connection_name="Local Ollama",
        base_url="http://localhost:11434/v1",
        encrypted_api_key="",
        masked_api_key="",
        additional_config={},
        connection_status="connected",
        last_verified_at=now,
        created_at=now,
        updated_at=now,
    )
    dao.add_connection(local_conn)
    dao.upsert_models(local_conn, [DiscoveredModel(model_id="llama3.2", display_name="llama3.2")])
    dao.update_model_access_status(local_id, "llama3.2", "VERIFIED", latency_ms=120)

    settings = Settings(_env_file=None)
    inf = InferenceService(
        dao=dao,
        connection_service=ConnectionService(dao=dao, cipher=cipher, settings=settings),
        settings=settings,
    )

    fast = inf.resolve_route_decision(
        requested_model="auto",
        messages=[{"role": "user", "content": "Explain caching"}],
        routing_profile="fast",
    )
    assert fast.model == "gpt-4o-mini"

    quality = inf.resolve_route_decision(
        requested_model="auto",
        messages=[{"role": "user", "content": "Explain caching"}],
        routing_profile="quality",
    )
    assert quality.model == "claude-opus-4"

    private = inf.resolve_route_decision(
        requested_model="auto",
        messages=[{"role": "user", "content": "Explain caching"}],
        routing_profile="private",
    )
    assert private.provider_code == "ollama"
    assert private.model == "llama3.2"

    with pytest.raises(HTTPException) as exc_info:
        inf.resolve_route_decision(
            requested_model="gpt-4o-mini",
            messages=[{"role": "user", "content": "hi"}],
            routing_profile="private",
        )
    assert exc_info.value.status_code == 403


def test_p1_1_capability_verification_and_connection_version_invalidation(tmp_path) -> None:  # type: ignore[no-untyped-def]
    import asyncio
    from datetime import UTC, datetime
    from uuid import uuid4

    from llm_playground.api.base import BaseLLMProvider, DiscoveredModel
    from llm_playground.config import Settings
    from llm_playground.dao.base import ConnectionRecord
    from llm_playground.dao.sqlite_dao import SqliteDAO
    from llm_playground.db.database import Database
    from llm_playground.helpers.security import CredentialCipher
    from llm_playground.schemas.connections import ConnectionUpdateRequest
    from llm_playground.services.connection_service import ConnectionService

    class _ProbeAdapter(BaseLLMProvider):
        async def validate_connection(self) -> tuple[bool, str]:
            return True, "ok"

        async def list_models(self) -> list[DiscoveredModel]:
            return []

        async def verify_model(self, model_id: str) -> tuple[str, str | None]:
            return ("VERIFIED", None) if model_id == "gpt-4o-mini" else ("ACCESS_DENIED", "403")

        async def chat_completion(self, *, model, messages, temperature=0.7, max_tokens=None):  # type: ignore[no-untyped-def]
            raise NotImplementedError

        async def stream_completion(self, *, model, messages, temperature=0.7, max_tokens=None):  # type: ignore[no-untyped-def]
            yield "ok"

        async def create_embeddings(self, *, model, inputs):  # type: ignore[no-untyped-def]
            raise NotImplementedError

    db = Database(str(tmp_path / "p1_cap.db"))
    dao = SqliteDAO(db)
    cipher = CredentialCipher("s")
    settings = Settings(_env_file=None, model_verification_ttl_seconds=3600)
    svc = ConnectionService(dao=dao, cipher=cipher, settings=settings)

    now = datetime.now(UTC)
    conn_id = uuid4()
    conn_rec = ConnectionRecord(
        id=conn_id,
        tenant_id="default",
        provider_code="openai",
        connection_name="Primary",
        base_url="https://api.openai.com/v1",
        encrypted_api_key=cipher.encrypt("sk-1"),
        masked_api_key="sk-...1",
        additional_config={},
        connection_status="connected",
        last_verified_at=now,
        created_at=now,
        updated_at=now,
    )
    dao.add_connection(conn_rec)
    dao.upsert_models(
        conn_rec,
        [
            DiscoveredModel(model_id="gpt-4o-mini", display_name="mini"),
            DiscoveredModel(model_id="claude-opus-4", display_name="opus"),
        ],
    )
    svc.get_adapter_for_record = lambda rec: _ProbeAdapter()  # type: ignore[method-assign]

    asyncio.run(svc.test_model_access(conn_id, "gpt-4o-mini"))
    asyncio.run(svc.test_model_access(conn_id, "claude-opus-4"))

    cap_mini = dao.get_capability_verification(conn_id, "gpt-4o-mini", "chat")
    assert cap_mini is not None
    assert cap_mini.status == "VERIFIED"
    assert cap_mini.connection_version == 1
    assert cap_mini.expires_at is not None

    cap_opus = dao.get_capability_verification(conn_id, "claude-opus-4", "chat")
    assert cap_opus is not None
    assert cap_opus.status == "UNSUPPORTED"
    assert cap_opus.failure_code == "ACCESS_DENIED"

    # Rotating API key bumps connection_version to 2 and marks capability verifications STALE
    svc.update_connection(conn_id, ConnectionUpdateRequest(api_key="sk-2"))
    updated_conn = dao.get_connection(conn_id)
    assert updated_conn is not None
    assert updated_conn.connection_version == 2
    stale_mini = dao.get_capability_verification(conn_id, "gpt-4o-mini", "chat")
    assert stale_mini is not None
    assert stale_mini.status == "STALE"
    db.close()


def test_p1_2_protected_segment_query_rewriter_preserves_code_urls_and_constraints() -> None:
    noisy_with_code = (
        "Hi there,   could you please   explain this code in 3 bullet points "
        "and do not modify it?\n"
        "```python\n"
        "if user.is_admin:\n"
        "    grant_access()\n"
        "```\n"
        "See https://example.com/docs?a=1&b=2 for details."
    )
    res = rewrite_query_adaptively([{"role": "user", "content": noisy_with_code}])
    assert res.applied is True
    assert res.protected_segments_preserved is True
    assert res.constraints_preserved is True
    assert "    grant_access()\n" in res.rewritten_query
    assert "https://example.com/docs?a=1&b=2" in res.rewritten_query
    assert "3" in res.rewritten_query
    assert "do not modify" in res.rewritten_query
    assert res.rewritten_query.startswith("Explain this code")

    # Multilingual query with clean spacing stays intact without corruption
    multilingual = "Por favor explica cómo funciona el rate limiting en FastAPI."
    res_es = rewrite_query_adaptively([{"role": "user", "content": multilingual}])
    assert res_es.applied is False
    assert res_es.rewritten_query == multilingual

    # Literal placeholder-like text in user message never collides with internal placeholders
    tricky = "Hi there,   please explain __SEG_0__ and __PROTECTED_SEG_0__ in `my_func()`."
    res_tricky = rewrite_query_adaptively([{"role": "user", "content": tricky}])
    assert res_tricky.applied is True
    assert "__SEG_0__" in res_tricky.rewritten_query
    assert "__PROTECTED_SEG_0__" in res_tricky.rewritten_query
    assert "`my_func()`" in res_tricky.rewritten_query


def test_p1_3_and_p1_4_combined_model_connection_ranking_and_versioned_decision(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    import asyncio
    from dataclasses import FrozenInstanceError
    from datetime import UTC, datetime, timedelta
    from uuid import uuid4

    import pytest
    from fastapi import HTTPException

    from llm_playground.api.base import BaseLLMProvider, DiscoveredModel
    from llm_playground.config import Settings
    from llm_playground.dao.base import CapabilityVerificationRecord, ConnectionRecord
    from llm_playground.dao.sqlite_dao import SqliteDAO
    from llm_playground.db.database import Database
    from llm_playground.helpers.security import CredentialCipher
    from llm_playground.intelligence import (
        RANKING_VERSION,
        ExecutionCandidate,
        rank_execution_candidates,
    )
    from llm_playground.services.connection_service import ConnectionService
    from llm_playground.services.inference_service import DecisionContext, InferenceService

    db = Database(str(tmp_path / "p1_3_4.db"))
    dao = SqliteDAO(db)
    cipher = CredentialCipher("s")
    settings = Settings(_env_file=None, model_verification_ttl_seconds=3600)
    conn_svc = ConnectionService(dao=dao, cipher=cipher, settings=settings)
    inf = InferenceService(dao=dao, connection_service=conn_svc, settings=settings)

    now = datetime.now(UTC)
    conn_fast_id = uuid4()
    conn_slow_id = uuid4()
    for cid, name in ((conn_fast_id, "FastConn"), (conn_slow_id, "SlowConn")):
        rec = ConnectionRecord(
            id=cid,
            tenant_id="default",
            provider_code="openai",
            connection_name=name,
            base_url="https://api.openai.com/v1",
            encrypted_api_key=cipher.encrypt("sk-1"),
            masked_api_key="sk-...1",
            additional_config={},
            connection_status="connected",
            last_verified_at=now,
            created_at=now,
            updated_at=now,
        )
        dao.add_connection(rec)
        dao.upsert_models(rec, [DiscoveredModel(model_id="gpt-4o-mini", display_name="mini")])

    dao.update_model_access_status(conn_fast_id, "gpt-4o-mini", "VERIFIED", latency_ms=35)
    dao.update_model_access_status(conn_slow_id, "gpt-4o-mini", "VERIFIED", latency_ms=900)
    dao.upsert_capability_verification(
        CapabilityVerificationRecord(
            id=uuid4(),
            connection_id=conn_fast_id,
            connection_version=1,
            model_id="gpt-4o-mini",
            capability="chat",
            status="VERIFIED",
            verified_at=now,
            expires_at=now + timedelta(hours=1),
            latency_ms=35,
        )
    )
    dao.upsert_capability_verification(
        CapabilityVerificationRecord(
            id=uuid4(),
            connection_id=conn_slow_id,
            connection_version=1,
            model_id="gpt-4o-mini",
            capability="chat",
            status="VERIFIED",
            verified_at=now - timedelta(minutes=45),
            expires_at=now + timedelta(minutes=15),
            latency_ms=900,
        )
    )

    decision = inf.resolve_route_decision(
        requested_model="auto",
        messages=[{"role": "user", "content": "Explain caching"}],
        tenant_id="default",
        project_id="default",
        execution_id="exec_test123",
        input_tokens=40,
        max_output_tokens=200,
        effective_policy_fingerprint="concise:auto",
        prompt_version="general_assistant:1",
    )
    assert decision.connection_id == conn_fast_id
    assert isinstance(decision.context, DecisionContext)
    assert decision.context.execution_id == "exec_test123"
    assert decision.context.ranking_version == RANKING_VERSION
    assert decision.context.effective_policy_fingerprint == "concise:auto"
    assert decision.context.prompt_version == "general_assistant:1"
    assert decision.primary is not None
    assert decision.primary.connection_id == conn_fast_id
    assert decision.primary.maximum_cost_micro_usd is not None
    with pytest.raises(FrozenInstanceError):
        decision.context.execution_id = "tampered"  # type: ignore[misc]

    # Mark FastConn capability STALE -> joint ranker automatically skips it and picks SlowConn
    dao.upsert_capability_verification(
        CapabilityVerificationRecord(
            id=uuid4(),
            connection_id=conn_fast_id,
            connection_version=1,
            model_id="gpt-4o-mini",
            capability="chat",
            status="STALE",
            verified_at=now,
            expires_at=now + timedelta(hours=1),
        )
    )
    decision_after = inf.resolve_route_decision(
        requested_model="auto",
        messages=[{"role": "user", "content": "Explain caching"}],
        tenant_id="default",
    )
    assert decision_after.connection_id == conn_slow_id

    # Stale probe race: if connection_version changes mid-probe, test_model_access returns 409
    class _SlowProbeAdapter(BaseLLMProvider):
        async def validate_connection(self) -> tuple[bool, str]:
            return True, "ok"

        async def list_models(self) -> list[DiscoveredModel]:
            return []

        async def verify_model(self, model_id: str) -> tuple[str, str | None]:
            conn_rec = dao.get_connection(conn_slow_id)
            assert conn_rec is not None
            conn_rec.connection_version += 1
            dao.update_connection(conn_rec)
            return "VERIFIED", None

        async def chat_completion(self, *, model, messages, temperature=0.7, max_tokens=None):  # type: ignore[no-untyped-def]
            raise NotImplementedError

        async def stream_completion(self, *, model, messages, temperature=0.7, max_tokens=None):  # type: ignore[no-untyped-def]
            yield "ok"

        async def create_embeddings(self, *, model, inputs):  # type: ignore[no-untyped-def]
            raise NotImplementedError

    conn_svc.get_adapter_for_record = lambda rec: _SlowProbeAdapter()  # type: ignore[method-assign]
    with pytest.raises(HTTPException) as race_exc:
        asyncio.run(conn_svc.test_model_access(conn_slow_id, "gpt-4o-mini"))
    assert race_exc.value.status_code == 409

    # Direct rank_execution_candidates: filters OPEN circuit and penalizes uncertainty
    scored = rank_execution_candidates(
        task="coding_debug",
        tier="code",
        candidates=[
            ExecutionCandidate(
                model_id="gpt-4o",
                connection_id=conn_fast_id,
                connection_version=1,
                provider_code="openai",
                circuit_state="OPEN",
            ),
            ExecutionCandidate(
                model_id="gpt-4o-mini",
                connection_id=conn_slow_id,
                connection_version=1,
                provider_code="openai",
                last_test_latency_ms=50,
            ),
        ],
    )
    assert len(scored) == 1
    assert scored[0].model_id == "gpt-4o-mini"
    db.close()


def test_p1_5_authorization_aware_cache_isolation_and_fallback_poisoning(
    monkeypatch,
) -> None:  # type: ignore[no-untyped-def]
    import asyncio
    from datetime import UTC, datetime
    from uuid import uuid4

    from llm_playground.api.base import (
        BaseLLMProvider,
        ChatCompletionResult,
        DiscoveredModel,
        ProviderError,
    )
    from llm_playground.config import Settings
    from llm_playground.dao.base import ConnectionRecord, InMemoryDAO
    from llm_playground.helpers.response_cache import TTLCache
    from llm_playground.helpers.security import CredentialCipher
    from llm_playground.schemas.completions import ChatCompletionRequest, ChatMessage
    from llm_playground.services.connection_service import ConnectionService
    from llm_playground.services.inference_service import InferenceService

    # 1. Policy fingerprint, auth scope, and connection_version isolate cache keys
    msgs = [{"role": "user", "content": "hi"}]
    k1 = TTLCache.make_key(
        tenant_id="t1",
        project_id="p1",
        authorization_scope="key-a",
        policy_fingerprint="concise:auto",
        connection_id="c1",
        connection_version=1,
        model="gpt-4o-mini",
        messages=msgs,
        temperature=0.0,
    )
    k2 = TTLCache.make_key(
        tenant_id="t1",
        project_id="p1",
        authorization_scope="key-b",
        policy_fingerprint="concise:auto",
        connection_id="c1",
        connection_version=1,
        model="gpt-4o-mini",
        messages=msgs,
        temperature=0.0,
    )
    k3 = TTLCache.make_key(
        tenant_id="t1",
        project_id="p1",
        authorization_scope="key-a",
        policy_fingerprint="concise:auto",
        connection_id="c1",
        connection_version=2,
        model="gpt-4o-mini",
        messages=msgs,
        temperature=0.0,
    )
    assert len({k1, k2, k3}) == 3

    # 2. Fallback response must NOT poison primary model's cache key
    class _FbAdapter(BaseLLMProvider):
        def __init__(self, fail: bool) -> None:
            self._fail = fail

        async def validate_connection(self) -> tuple[bool, str]:
            return True, "ok"

        async def list_models(self) -> list[DiscoveredModel]:
            return []

        async def verify_model(self, model_id: str) -> tuple[str, str | None]:
            return "VERIFIED", None

        async def chat_completion(self, *, model, messages, temperature=0.7, max_tokens=None):  # type: ignore[no-untyped-def]
            if self._fail:
                raise ProviderError("down", status_code=503, code="UPSTREAM_UNAVAILABLE")
            return ChatCompletionResult(
                id="c-fb",
                model=model,
                content="fallback-reply",
                finish_reason="stop",
                prompt_tokens=4,
                completion_tokens=2,
                total_tokens=6,
            )

        async def stream_completion(self, *, model, messages, temperature=0.7, max_tokens=None):  # type: ignore[no-untyped-def]
            yield "ok"

        async def create_embeddings(self, *, model, inputs):  # type: ignore[no-untyped-def]
            raise NotImplementedError

    dao = InMemoryDAO()
    now = datetime.now(UTC)
    cipher = CredentialCipher("s")
    conn_id = uuid4()
    conn_rec = ConnectionRecord(
        id=conn_id,
        tenant_id="default",
        provider_code="openai",
        connection_name="Primary",
        base_url="https://api.openai.com/v1",
        encrypted_api_key=cipher.encrypt("sk-1"),
        masked_api_key="sk-...1",
        additional_config={},
        connection_status="connected",
        last_verified_at=now,
        created_at=now,
        updated_at=now,
    )
    dao.add_connection(conn_rec)
    dao.upsert_models(
        conn_rec,
        [
            DiscoveredModel(model_id="gpt-4o", display_name="4o"),
            DiscoveredModel(model_id="gpt-4o-mini", display_name="mini"),
        ],
    )
    dao.update_model_access_status(conn_id, "gpt-4o", "VERIFIED", latency_ms=50)
    dao.update_model_access_status(conn_id, "gpt-4o-mini", "VERIFIED", latency_ms=60)

    settings = Settings(_env_file=None)
    cache = TTLCache()
    inf = InferenceService(
        dao=dao,
        connection_service=ConnectionService(dao=dao, cipher=cipher, settings=settings),
        settings=settings,
        cache=cache,
    )
    decision = inf.resolve_route_decision(
        requested_model="auto",
        messages=[{"role": "user", "content": "Explain caching"}],
        routing_profile="quality",
    )
    assert decision.model == "gpt-4o"
    assert decision.fallbacks[0].model == "gpt-4o-mini"

    req = ChatCompletionRequest(
        model="auto",
        messages=[ChatMessage(role="user", content="Explain caching")],
        temperature=0.0,
    )
    _, primary_key = inf.lookup_cached_completion(
        req,
        target_model=decision.model,
        tenant_id="default",
        project_id="default",
        messages=[{"role": "user", "content": "Explain caching"}],
        max_tokens=100,
        decision=decision,
        authorization_scope="key-a",
    )
    assert primary_key

    # no-store bypasses cache
    no_store_req = ChatCompletionRequest(
        model="auto",
        messages=[ChatMessage(role="user", content="Explain caching")],
        temperature=0.0,
        cache_control="no-store",
    )
    _, no_store_key = inf.lookup_cached_completion(
        no_store_req,
        target_model=decision.model,
        tenant_id="default",
        project_id="default",
        messages=[{"role": "user", "content": "Explain caching"}],
        max_tokens=100,
        decision=decision,
    )
    assert no_store_key == ""

    monkeypatch.setattr(
        inf,
        "_adapter_for_decision",
        lambda dec, *, tenant_id: _FbAdapter(dec.model == "gpt-4o"),
    )
    resp, _ = asyncio.run(
        inf.execute_chat_completion(
            req,
            target_model=decision.model,
            cache_key=primary_key,
            tenant_id="default",
            allowed_providers=None,
            messages=[{"role": "user", "content": "Explain caching"}],
            max_tokens=100,
            decision=decision,
        )
    )
    assert resp.model == "gpt-4o-mini"
    # Primary key must remain empty (not poisoned by fallback response)
    assert cache.get(primary_key) is None


def test_p1_6_response_validation_and_bounded_sse_stream() -> None:
    import math

    import pytest

    from llm_playground.api.base import (
        MAX_UPSTREAM_RESPONSE_BYTES,
        ChatCompletionResult,
        EmbeddingResult,
        ProviderError,
        validate_chat_result,
        validate_embedding_result,
    )

    with pytest.raises(ProviderError) as big_exc:
        validate_chat_result(
            ChatCompletionResult(id="1", model="m", content="x" * (MAX_UPSTREAM_RESPONSE_BYTES + 1))
        )
    assert big_exc.value.status_code == 502

    with pytest.raises(ProviderError):
        validate_chat_result(
            ChatCompletionResult(id="1", model="m", content="ok", prompt_tokens=-1)
        )

    with pytest.raises(ProviderError):
        validate_embedding_result(
            EmbeddingResult(model="e", embeddings=[[0.1, math.nan]]),
            expected_count=1,
        )

    with pytest.raises(ProviderError):
        validate_embedding_result(
            EmbeddingResult(model="e", embeddings=[[0.1, 0.2]]),
            expected_count=2,
        )

    with pytest.raises(ProviderError):
        validate_embedding_result(
            EmbeddingResult(model="e", embeddings=[[0.1, 0.2], [0.1, 0.2, 0.3]]),
            expected_count=2,
        )

    # Exact temperature in cache keys (no 2-decimal rounding collision)
    from llm_playground.helpers.response_cache import TTLCache

    t0 = TTLCache.make_key(model="m", messages=[{"role": "user", "content": "x"}], temperature=0.0)
    t1 = TTLCache.make_key(
        model="m", messages=[{"role": "user", "content": "x"}], temperature=0.004
    )
    assert t0 != t1


def test_p2_postgres_migration_sql_and_redis_lease_renewal_script() -> None:
    from pathlib import Path

    from llm_playground.helpers.redis_state import _RELEASE_PERMIT_LUA, _RENEW_PERMIT_LUA

    sql = (
        Path(__file__).resolve().parents[1] / "migrations" / "0001_postgres_initial.sql"
    ).read_text()
    for table in (
        "tenants",
        "projects",
        "llm_providers",
        "llm_connections",
        "llm_models",
        "model_capability_verifications",
        "virtual_keys",
        "usage_reservations",
        "usage_logs",
        "revocation_requests",
        "audit_events",
    ):
        assert f"CREATE TABLE IF NOT EXISTS {table}" in sql
    assert "FOREIGN KEY (tenant_id, project_id) REFERENCES projects (tenant_id, id)" in sql
    assert "ZSCORE" in _RENEW_PERMIT_LUA
    assert "removed_g > 0 or removed_s > 0" in _RELEASE_PERMIT_LUA
