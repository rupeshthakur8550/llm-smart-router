"""Regression & contract tests for the 60-query routing evaluation suite."""

from __future__ import annotations

import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from llm_playground.api.base import DiscoveredModel
from llm_playground.config import Settings
from llm_playground.dao.base import (
    CapabilityVerificationRecord,
    ConnectionRecord,
    ProjectRecord,
    TenantRecord,
)
from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database
from llm_playground.helpers.query_router import classify_query_intent
from llm_playground.helpers.security import CredentialCipher
from llm_playground.schemas.completions import (
    ChatCompletionChoice,
    ChatCompletionResponse,
    ChatResponseMessage,
    UsageStats,
)
from llm_playground.services.connection_service import ConnectionService
from llm_playground.services.inference_service import InferenceService

_SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "evaluate_live_routing.py"
_SPEC = importlib.util.spec_from_file_location("evaluate_live_routing", _SCRIPT_PATH)
assert _SPEC and _SPEC.loader
_MOD = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MOD)
_redact = _MOD._redact
compute_summary = _MOD.compute_summary
load_queries = _MOD.load_queries
render_markdown_report = _MOD.render_markdown_report

DATASET_PATH = Path(__file__).parent / "evaluation" / "routing_queries.jsonl"


def test_eval_dataset_has_60_queries_and_valid_schema() -> None:
    rows = load_queries(DATASET_PATH)
    assert len(rows) == 60
    ids = [r["query_id"] for r in rows]
    assert ids == [f"Q{i:02d}" for i in range(1, 61)]
    for r in rows:
        assert r["query"]
        assert r["expected_task"]
        assert r["expected_tier"] in ("economy", "balanced", "code", "reasoning")
        assert r["expected_role"]
        assert r["expected_model"] in ("claude-haiku-5-5", "gpt-6-luna")
    assert all(r["ambiguous"] is True for r in rows if int(r["query_id"][1:]) >= 53)

    # --limit and --query-ids filtering
    assert len(load_queries(DATASET_PATH, limit=5)) == 5
    subset = load_queries(DATASET_PATH, query_ids={"Q13", "Q23", "Q41"})
    assert [r["query_id"] for r in subset] == ["Q13", "Q23", "Q41"]


def test_eval_summary_report_and_secret_redaction() -> None:
    dirty = "Authorization: Bearer llmp_secret_123 and key sk-live-9999"
    redacted = _redact(dirty)
    assert "llmp_secret_123" not in redacted
    assert "sk-live-9999" not in redacted

    sample_results = [
        {
            "query_id": "Q01",
            "category": "chitchat",
            "ambiguous": False,
            "query": "Hi",
            "expected_task": "trivial_chitchat",
            "actual_task": "trivial_chitchat",
            "expected_tier": "economy",
            "actual_tier": "economy",
            "expected_role": "general_assistant",
            "actual_role": "general_assistant",
            "expected_model": "claude-haiku-5-5",
            "planned_model": "claude-haiku-5-5",
            "actual_model": "claude-haiku-5-5",
            "latency_ms": 120.0,
            "http_status": 200,
        },
        {
            "query_id": "Q53",
            "category": "ambiguous_stress",
            "ambiguous": True,
            "query": "Explain recursion and write Python code",
            "expected_task": "code_generation",
            "actual_task": "text_summary_qa",
            "expected_tier": "code",
            "actual_tier": "balanced",
            "expected_role": "senior_software_engineer",
            "actual_role": "general_assistant",
            "expected_model": "claude-haiku-5-5",
            "planned_model": "claude-haiku-5-5",
            "actual_model": "claude-haiku-5-5",
            "latency_ms": 200.0,
            "http_status": 200,
        },
    ]
    summary = compute_summary(sample_results)
    assert summary["total_queries"] == 2
    assert summary["succeeded"] == 2
    assert summary["tier_accuracy_non_ambiguous_pct"] == 100.0
    md = render_markdown_report(
        summary=summary,
        results=sample_results,
        concurrency=1,
        generated_at="2027-01-01T00:00:00+00:00",
    )
    assert "Tier Confusion Matrix" in md
    assert "Ambiguous Stress Prompts" in md


def test_two_model_selection_and_baseline_query_cases(tmp_path: Path) -> None:
    dao = SqliteDAO(Database(str(tmp_path / "two_model.db")))
    cipher = CredentialCipher("eval-enc")
    settings = Settings(encryption_key="eval-enc", key_hash_pepper="eval-p")
    conn_svc = ConnectionService(dao=dao, settings=settings, cipher=cipher)
    inf = InferenceService(dao=dao, connection_service=conn_svc, settings=settings)
    now = datetime.now(UTC)
    dao.create_tenant(TenantRecord(id="t1", name="t1", is_active=True, created_at=now))
    dao.create_project(
        ProjectRecord(id="p1", tenant_id="t1", name="p1", is_active=True, created_at=now)
    )

    cid = uuid4()
    conn = ConnectionRecord(
        id=cid,
        tenant_id="t1",
        provider_code="openai",
        connection_name="TwoModel",
        base_url="https://api.openai.com/v1",
        encrypted_api_key=cipher.encrypt("sk-test"),
        masked_api_key="sk-...test",
        additional_config={},
        connection_status="connected",
        last_verified_at=now,
        created_at=now,
        updated_at=now,
    )
    dao.add_connection(conn)
    models = [
        DiscoveredModel(
            model_id="claude-haiku-5-5",
            display_name="Claude Haiku 5.5",
            model_type="chat",
            context_window=200_000,
            capabilities={"chat": True},
        ),
        DiscoveredModel(
            model_id="gpt-6-luna",
            display_name="GPT-6 Luna",
            model_type="chat",
            context_window=200_000,
            capabilities={"chat": True, "reasoning": True},
        ),
    ]
    dao.upsert_models(conn, models)
    for m in models:
        dao.update_model_access_status(cid, m.model_id, "VERIFIED", latency_ms=20, tenant_id="t1")
        dao.upsert_capability_verification(
            CapabilityVerificationRecord(
                id=uuid4(),
                connection_id=cid,
                connection_version=1,
                model_id=m.model_id,
                capability="chat",
                status="VERIFIED",
                verified_at=now,
                expires_at=now + timedelta(hours=1),
                latency_ms=20,
            )
        )

    # Regression assertions: coding -> code, math -> reasoning -> gpt-6-luna, JSON -> economy
    assert (
        classify_query_intent(
            [{"role": "user", "content": "Extract the name and email as JSON only."}]
        ).tier
        == "economy"
    )
    assert (
        classify_query_intent(
            [
                {
                    "role": "user",
                    "content": (
                        "Write a Python function that checks whether a string is a palindrome."
                    ),
                }
            ]
        ).tier
        == "code"
    )
    math_intent = classify_query_intent(
        [
            {
                "role": "user",
                "content": "A bat and a ball cost $1.10 together. Explain your reasoning.",
            }
        ]
    )
    assert math_intent.tier == "reasoning"
    math_dec = inf.resolve_route_decision(
        tenant_id="t1",
        project_id="p1",
        requested_model="auto",
        messages=[
            {
                "role": "user",
                "content": "A bat and a ball cost $1.10 together. Explain your reasoning.",
            }
        ],
    )
    assert math_dec.model == "gpt-6-luna"

    # Mixed coding + explanation -> code
    assert (
        classify_query_intent(
            [
                {
                    "role": "user",
                    "content": (
                        "Explain recursion, then write a Python implementation of "
                        "factorial using recursion."
                    ),
                }
            ]
        ).tier
        == "code"
    )

    # Empty assistant content on reasoning models must not crash ChatCompletionResponse
    empty_resp = ChatCompletionResponse(
        id="r1",
        model="gpt-6-luna",
        choices=[
            ChatCompletionChoice(
                index=0,
                message=ChatResponseMessage(role="assistant", content=""),
                finish_reason="length",
            )
        ],
        usage=UsageStats(prompt_tokens=10, completion_tokens=120, total_tokens=130),
    )
    assert empty_resp.choices[0].message.content == ""
