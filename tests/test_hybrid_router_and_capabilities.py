from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException

from llm_playground.api.base import DiscoveredModel
from llm_playground.api.capabilities import get_model_capabilities
from llm_playground.config import Settings
from llm_playground.dao.base import ConnectionRecord
from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database
from llm_playground.helpers.query_router import (
    classify_query_intent,
    select_model_for_capabilities,
)
from llm_playground.helpers.security import CredentialCipher
from llm_playground.helpers.semantic_router import LocalSemanticClassifier
from llm_playground.services.connection_service import ConnectionService
from llm_playground.services.inference_service import InferenceService


def test_local_semantic_classifier_handles_ambiguous_prompts() -> None:
    clf = LocalSemanticClassifier()
    assert (
        clf.classify(
            "Can you help me untangle why my async worker keeps deadlocking on "
            "connection pool checkout?"
        )
        == "coding_debug"
    )
    assert (
        clf.classify("Compare CAP theorem trade offs for geo replicated consensus systems.")
        == "deep_reasoning_math"
    )

    intent = classify_query_intent(
        [{"role": "user", "content": "Fix the race condition in my async fastapi worker."}]
    )
    assert intent.task == "coding_debug"
    assert intent.tier == "code"


@pytest.mark.parametrize(
    ("genre", "prompt", "expected_task", "expected_role"),
    [
        ("greeting", "Hi", "trivial_chitchat", "general_assistant"),
        ("normal_question", "What causes rain?", "text_summary_qa", "general_assistant"),
        (
            "coding",
            "Fix this Python bug: ```python\ndef add(a,b):\n return a-b\n```",
            "coding_debug",
            "senior_backend_engineer",
        ),
        (
            "deep_math",
            "Prove that the square root of 2 is irrational.",
            "deep_reasoning_math",
            "research_analyst",
        ),
        (
            "physics",
            "Derive the equation for orbital velocity from Newton's laws.",
            "deep_reasoning_math",
            "research_analyst",
        ),
        (
            "security",
            "Review a login API for JWT security risks.",
            "deep_reasoning_math",
            "security_architect",
        ),
        (
            "json",
            "Extract name and age as JSON from: Ada is 35.",
            "structured_json_extract",
            "data_engineer",
        ),
        (
            "web_request",
            "Search the web for today's weather in Delhi.",
            "text_summary_qa",
            "general_assistant",
        ),
    ],
)
def test_genre_intent_coverage(
    genre: str, prompt: str, expected_task: str, expected_role: str
) -> None:
    """Check task and role routing without claiming external web or model quality."""
    intent = classify_query_intent([{"role": "user", "content": prompt}])
    assert intent.task == expected_task, genre
    assert intent.role == expected_role, genre


def test_capability_registry_and_health_aware_model_selection() -> None:
    opus_caps = get_model_capabilities("claude-opus-4")
    assert opus_caps.reasoning is True
    assert opus_caps.supports_vision is True
    assert opus_caps.context_window == 200_000

    embed_caps = get_model_capabilities("text-embedding-3-small")
    assert embed_caps.supports_embeddings is True
    assert embed_caps.supports_chat is False

    # Skips ACCESS_DENIED and UNAVAILABLE, prefers VERIFIED + cheapest for economy
    candidates = [
        ("gpt-4o", "VERIFIED"),
        ("gpt-4o-mini", "VERIFIED"),
        ("claude-opus-4", "ACCESS_DENIED"),
        ("deepseek-coder", "UNAVAILABLE"),
    ]
    assert (
        select_model_for_capabilities(
            tier="economy",
            candidate_models=candidates,
            default_model="gpt-4o",
        )
        == "gpt-4o-mini"
    )
    assert (
        select_model_for_capabilities(
            tier="code",
            candidate_models=[("gpt-4o-mini", "VERIFIED"), ("claude-sonnet-4", "VERIFIED")],
            default_model="gpt-4o-mini",
        )
        == "claude-sonnet-4"
    )
    # Does not pick ACCESS_DENIED claude-opus-4 even for reasoning
    assert (
        select_model_for_capabilities(
            tier="reasoning",
            candidate_models=candidates,
            default_model="gpt-4o",
        )
        == "gpt-4o"
    )


def test_inference_service_uses_tenant_capability_ranking(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "cap_route.db"))
    dao = SqliteDAO(db)
    now = datetime.now(UTC)
    conn = ConnectionRecord(
        id=uuid4(),
        tenant_id="default",
        provider_code="openai",
        connection_name="Default OpenAI",
        base_url="https://api.openai.com/v1",
        encrypted_api_key="enc",
        masked_api_key="sk-****1234",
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
            DiscoveredModel(model_id="gpt-4o-mini", display_name="gpt-4o-mini"),
            DiscoveredModel(model_id="gpt-4o", display_name="gpt-4o"),
            DiscoveredModel(model_id="claude-opus-4", display_name="claude-opus-4"),
            DiscoveredModel(model_id="text-embedding-3-small", display_name="embed"),
        ],
    )
    dao.update_model_access_status(conn.id, "gpt-4o-mini", "VERIFIED", latency_ms=50)
    dao.update_model_access_status(conn.id, "gpt-4o", "VERIFIED", latency_ms=120)

    settings = Settings()
    conn_svc = ConnectionService(dao=dao, cipher=CredentialCipher("s"), settings=settings)
    inf_svc = InferenceService(dao=dao, connection_service=conn_svc, settings=settings)

    model, task, tier = inf_svc.resolve_route(
        requested_model="auto",
        messages=[{"role": "user", "content": "hi"}],
        tenant_id="default",
    )
    assert task == "trivial_chitchat"
    assert tier == "economy"
    assert model == "gpt-4o-mini"
    with pytest.raises(HTTPException) as denied:
        inf_svc.resolve_route(
            requested_model="auto",
            messages=[{"role": "user", "content": "hi"}],
            allowed_models=["claude-opus-4"],
            connection_id=conn.id,
        )
    assert denied.value.status_code == 503

    selected, _, _ = inf_svc.resolve_route(
        requested_model="auto",
        messages=[{"role": "user", "content": "hi"}],
        allowed_models=["gpt-4o", "claude-opus-4"],
        connection_id=conn.id,
    )
    assert selected == "gpt-4o"

    dao.update_model_access_status(conn.id, "gpt-4o-mini", "ACCESS_DENIED")
    dao.update_model_access_status(conn.id, "gpt-4o", "UNAVAILABLE")
    with pytest.raises(HTTPException) as unavailable:
        inf_svc.resolve_route(
            requested_model="auto",
            messages=[{"role": "user", "content": "hi"}],
            connection_id=conn.id,
        )
    assert unavailable.value.status_code == 503
    db.close()
