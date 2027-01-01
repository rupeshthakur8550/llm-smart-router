import math
import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from llm_playground.api.base import DiscoveredModel
from llm_playground.config import Settings
from llm_playground.dao.base import (
    CapabilityVerificationRecord,
    ConnectionDAO,
    ConnectionRecord,
    InMemoryDAO,
    ModelBenchmarkRecord,
)
from llm_playground.dao.postgres_dao import PostgresDAO
from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database
from llm_playground.db.postgres import PostgresDatabase
from llm_playground.intelligence.eval_dataset import (
    evaluate_classifier_baseline,
    load_eval_dataset,
)
from llm_playground.intelligence.model_ranker import (
    ExecutionCandidate,
    RoutingWeights,
    rank_execution_candidates,
)
from llm_playground.services.connection_service import ConnectionService
from llm_playground.services.inference_service import InferenceService


def _get_live_pg_url() -> str | None:
    url = os.environ.get("TEST_POSTGRES_URL") or "postgresql+psycopg://localhost:5432/postgres"
    try:
        eng = create_engine(url, connect_args={"connect_timeout": 2})
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
        eng.dispose()
    except Exception:
        return None
    db_name = f"llmp_test_{uuid4().hex[:10]}"
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f"CREATE DATABASE {db_name}"))
    admin.dispose()
    base = url.rsplit("/", 1)[0]
    return f"{base}/{db_name}"


def _drop_pg_db(test_url: str) -> None:
    base, db_name = test_url.rsplit("/", 1)
    admin = create_engine(f"{base}/postgres", isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(
            text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = :db AND pid <> pg_backend_pid()"
            ),
            {"db": db_name},
        )
        conn.execute(text(f"DROP DATABASE IF EXISTS {db_name}"))
    admin.dispose()


@pytest.fixture(params=["sqlite", "postgres"])
def bm_dao(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[ConnectionDAO]:
    if request.param == "sqlite":
        db = Database(str(tmp_path / "bm.db"))
        try:
            yield SqliteDAO(db)
        finally:
            db.close()
        return

    pg_url = _get_live_pg_url()
    if pg_url is None:
        pytest.skip("Live PostgreSQL not available")
    pg = PostgresDatabase(pg_url)
    try:
        yield PostgresDAO(pg)
    finally:
        pg.close()
        _drop_pg_db(pg_url)


def test_eval_dataset_loading_splits_and_baseline_metrics() -> None:
    ds = load_eval_dataset("2026-12-v1")
    assert ds.version == "2026-12-v1"
    assert len(ds.examples) >= 20
    assert len(ds.by_split("train")) > 0
    assert len(ds.by_split("val")) > 0
    assert len(ds.by_split("test")) > 0

    report = evaluate_classifier_baseline(ds, split=None)
    assert report.total == len(ds.examples)
    assert 0.0 <= report.accuracy <= 1.0
    assert 0.0 <= report.macro_f1 <= 1.0
    assert "balanced" in report.per_class
    assert "code" in report.per_class


def test_benchmark_registry_crud_and_invalidation(bm_dao: ConnectionDAO) -> None:
    now = datetime.now(UTC)
    rec = ModelBenchmarkRecord(
        id=uuid4(),
        model_id="gpt-4o-mini",
        model_version="2026-12",
        connection_id="",
        task_type="coding_debug",
        complexity_level="medium",
        dataset_version="2026-12-v1",
        evaluation_version="eval-v1",
        quality_score=0.88,
        confidence_lower_bound=0.84,
        sample_count=100,
        success_rate=0.99,
        schema_compliance_rate=0.98,
        constraint_preservation_rate=1.0,
        input_tokens_avg=120,
        output_tokens_avg=200,
        cost_micro_usd_avg=150,
        latency_p50_ms=320,
        latency_p95_ms=650,
        evaluated_at=now,
        expires_at=now + timedelta(days=7),
        status="ACTIVE",
    )
    bm_dao.upsert_benchmark_result(rec)
    rows = bm_dao.list_benchmark_results(["gpt-4o-mini"], "coding_debug")
    assert len(rows) == 1
    assert rows[0].confidence_lower_bound == pytest.approx(0.84)
    assert rows[0].status == "ACTIVE"

    updated = bm_dao.invalidate_model_benchmarks("gpt-4o-mini", model_version="2026-12")
    assert updated == 1
    rows2 = bm_dao.list_benchmark_results(["gpt-4o-mini"], "coding_debug")
    assert rows2[0].status == "INVALIDATED"


def test_benchmark_driven_ranking_quality_floor_and_tie_breaking() -> None:
    now = datetime.now(UTC)
    c1 = ExecutionCandidate(
        model_id="gpt-4o-mini",
        connection_id=uuid4(),
        connection_version=1,
        provider_code="openai",
        verified_at=now,
        benchmark_quality_score=0.93,
        benchmark_confidence_lb=0.90,
        benchmark_sample_count=200,
        benchmark_latency_p95_ms=300,
        benchmark_success_rate=0.99,
        benchmark_is_fresh=True,
    )
    c2 = ExecutionCandidate(
        model_id="gpt-4o",
        connection_id=uuid4(),
        connection_version=1,
        provider_code="openai",
        verified_at=now,
        benchmark_quality_score=0.85,
        benchmark_confidence_lb=0.82,
        benchmark_sample_count=200,
        benchmark_latency_p95_ms=900,
        benchmark_success_rate=0.98,
        benchmark_is_fresh=True,
    )
    # Candidate with NaN confidence must be safely skipped
    c_nan = ExecutionCandidate(
        model_id="bad-nan",
        connection_id=uuid4(),
        connection_version=1,
        provider_code="openai",
        verified_at=now,
        benchmark_confidence_lb=math.nan,
        benchmark_sample_count=10,
        benchmark_is_fresh=True,
    )
    ranked = rank_execution_candidates(
        task="coding_debug",
        tier="code",
        candidates=[c2, c1, c_nan],
        weights=RoutingWeights(min_quality_score=0.85),
        require_benchmark_evidence=True,
        now=now,
    )
    assert [r.model_id for r in ranked] == ["gpt-4o-mini", "gpt-4o"]
    assert ranked[0].meets_quality_floor is True
    assert ranked[1].meets_quality_floor is False
    assert "src=benchmark(n=200)" in ranked[0].selection_reason


def test_inference_service_consumes_fresh_benchmarks_and_ignores_stale() -> None:
    dao = InMemoryDAO()
    settings = Settings(encryption_key="test-secret-key", allow_private_base_urls=True)
    conn_svc = (
        ConnectionService(
            dao=dao, cipher=ConnectionService._default_cipher(settings), settings=settings
        )
        if hasattr(ConnectionService, "_default_cipher")
        else None
    )
    assert conn_svc is None  # verify clean explicit construction below
    from llm_playground.helpers.security import CredentialCipher

    cipher = CredentialCipher(settings.encryption_key)
    conn_svc = ConnectionService(dao=dao, cipher=cipher, settings=settings)
    inf_svc = InferenceService(dao=dao, connection_service=conn_svc, settings=settings)

    now = datetime.now(UTC)
    cid = uuid4()
    conn = ConnectionRecord(
        id=cid,
        tenant_id="default",
        provider_code="openai",
        connection_name="Test",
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
    dao.upsert_models(conn, [DiscoveredModel(model_id="gpt-4o-mini", display_name="Mini")])
    dao.update_model_access_status(cid, "gpt-4o-mini", "VERIFIED", latency_ms=25)
    dao.upsert_capability_verification(
        CapabilityVerificationRecord(
            id=uuid4(),
            connection_id=cid,
            connection_version=1,
            model_id="gpt-4o-mini",
            capability="chat",
            status="VERIFIED",
            verified_at=now,
            expires_at=now + timedelta(hours=1),
            latency_ms=25,
        )
    )
    dao.upsert_benchmark_result(
        ModelBenchmarkRecord(
            id=uuid4(),
            model_id="gpt-4o-mini",
            model_version="v1",
            connection_id="",
            task_type="text_summary_qa",
            complexity_level="low",
            dataset_version="2026-12-v1",
            evaluation_version="eval-v1",
            quality_score=0.91,
            confidence_lower_bound=0.87,
            sample_count=50,
            success_rate=1.0,
            schema_compliance_rate=1.0,
            constraint_preservation_rate=1.0,
            input_tokens_avg=50,
            output_tokens_avg=80,
            cost_micro_usd_avg=40,
            latency_p50_ms=200,
            latency_p95_ms=400,
            evaluated_at=now,
            expires_at=now + timedelta(days=7),
            status="ACTIVE",
        )
    )

    decision = inf_svc.resolve_route_decision(
        requested_model="auto",
        messages=[{"role": "user", "content": "Explain how HTTP keep-alive works in brief."}],
        tenant_id="default",
    )
    assert decision.model == "gpt-4o-mini"
    assert decision.primary is not None
    assert "src=benchmark(n=50)" in decision.primary.selection_reason

    # Invalidate benchmark -> falls back cleanly to prior
    dao.invalidate_model_benchmarks("gpt-4o-mini")
    decision2 = inf_svc.resolve_route_decision(
        requested_model="auto",
        messages=[{"role": "user", "content": "Explain how HTTP keep-alive works in brief."}],
        tenant_id="default",
    )
    assert decision2.primary is not None
    assert "src=prior" in decision2.primary.selection_reason
