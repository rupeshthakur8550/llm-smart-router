import math
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from llm_playground.dao.base import InMemoryDAO, ModelBenchmarkRecord
from llm_playground.dao.postgres_dao import PostgresDAO
from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database
from llm_playground.db.migrate import migrate_sqlite_to_postgres
from llm_playground.db.postgres import EXPECTED_POSTGRES_SCHEMA_REVISION, PostgresDatabase
from llm_playground.helpers.query_router import classify_query_intent
from llm_playground.intelligence.eval_dataset import (
    EvalDataset,
    EvalExample,
    evaluate_classifier_baseline,
    evaluate_query_rewriter,
    load_eval_dataset,
)
from llm_playground.intelligence.model_ranker import (
    ExecutionCandidate,
    RoutingWeights,
    compare_routing_baselines,
    pareto_frontier,
    rank_execution_candidates,
)
from llm_playground.intelligence.operational_scorer import OperationalTelemetryTracker
from llm_playground.intelligence.shadow_router import RankingConfig, ShadowRouter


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


def test_benchmark_poisoning_rejected_and_small_sample_cannot_bypass_floor() -> None:
    dao = InMemoryDAO()
    now = datetime.now(UTC)

    bad = ModelBenchmarkRecord(
        id=uuid4(),
        model_id="gpt-4o-mini",
        model_version="v1",
        connection_id="",
        task_type="coding_debug",
        complexity_level="medium",
        dataset_version="2026-12-v1",
        evaluation_version="eval-v1",
        quality_score=0.70,
        confidence_lower_bound=0.85,  # invalid: lb > quality_score
        sample_count=10,
        success_rate=1.0,
        schema_compliance_rate=1.0,
        constraint_preservation_rate=1.0,
        input_tokens_avg=50,
        output_tokens_avg=50,
        cost_micro_usd_avg=10,
        latency_p50_ms=100,
        latency_p95_ms=200,
        evaluated_at=now,
        expires_at=now + timedelta(days=1),
    )
    with pytest.raises(ValueError, match="confidence_lower_bound"):
        dao.upsert_benchmark_result(bad)

    # Small sample (n=5) with lb=0.70 must NOT pass min_quality_score=0.80 even if prior is 0.90+
    cand = ExecutionCandidate(
        model_id="claude-sonnet-4-5",
        connection_id=uuid4(),
        connection_version=1,
        provider_code="anthropic",
        verified_at=now,
        benchmark_quality_score=0.75,
        benchmark_confidence_lb=0.70,
        benchmark_sample_count=5,
        benchmark_is_fresh=True,
    )
    ranked = rank_execution_candidates(
        task="coding_debug",
        tier="code",
        candidates=[cand],
        weights=RoutingWeights(min_quality_score=0.80),
        require_benchmark_evidence=True,
        now=now,
    )
    assert len(ranked) == 1
    assert ranked[0].meets_quality_floor is False


def test_12_table_migration_and_alembic_0001_to_0002_upgrade(tmp_path: Path) -> None:
    pg_url = _get_live_pg_url()
    if pg_url is None:
        pytest.skip("Live PostgreSQL not available")

    # 1. Test Alembic upgrade from 0001_initial -> 0002_p3_benchmarks on empty DB
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", pg_url)
    command.upgrade(cfg, "0001_initial")
    pg_check1 = PostgresDatabase(pg_url, auto_create_schema=False)
    try:
        ok1, rev1 = pg_check1.verify_schema_revision(EXPECTED_POSTGRES_SCHEMA_REVISION)
        assert ok1 is False and rev1 == "0001_initial"
    finally:
        pg_check1.close()

    command.upgrade(cfg, "0002_p3_benchmarks")
    pg_check2 = PostgresDatabase(pg_url, auto_create_schema=False)
    try:
        ok2, rev2 = pg_check2.verify_schema_revision("0002_p3_benchmarks")
        assert ok2 is True and rev2 == "0002_p3_benchmarks"
    finally:
        pg_check2.close()

    # 2. Seed SQLite with benchmark record and verify 12-table migration preserves it
    sqlite_path = str(tmp_path / "p3_mig.db")
    sdb = Database(sqlite_path)
    try:
        sdao = SqliteDAO(sdb)
        now = datetime.now(UTC)
        sdao.upsert_benchmark_result(
            ModelBenchmarkRecord(
                id=uuid4(),
                model_id="gpt-4o-mini",
                model_version="v1",
                connection_id="",
                task_type="coding_debug",
                complexity_level="medium",
                dataset_version="2026-12-v1",
                evaluation_version="eval-v1",
                quality_score=0.90,
                confidence_lower_bound=0.86,
                sample_count=50,
                success_rate=1.0,
                schema_compliance_rate=1.0,
                constraint_preservation_rate=1.0,
                input_tokens_avg=50,
                output_tokens_avg=50,
                cost_micro_usd_avg=10,
                latency_p50_ms=100,
                latency_p95_ms=200,
                evaluated_at=now,
                expires_at=now + timedelta(days=7),
            )
        )
    finally:
        sdb.close()

    try:
        counts = migrate_sqlite_to_postgres(sqlite_path, pg_url, auto_create_schema=False)
        assert counts["model_benchmark_results"] == 1
        pg_verify = PostgresDatabase(pg_url, auto_create_schema=False)
        try:
            pdao = PostgresDAO(pg_verify)
            rows = pdao.list_benchmark_results(["gpt-4o-mini"], "coding_debug")
            assert len(rows) == 1 and rows[0].confidence_lower_bound == pytest.approx(0.86)
        finally:
            pg_verify.close()
    finally:
        _drop_pg_db(pg_url)


def test_dataset_leakage_guard_rewriter_eval_and_latency_budgets() -> None:
    ds = load_eval_dataset("2026-12-v1")
    assert len(ds.examples) >= 60

    # Leakage detection must reject same group_id in train and test
    leaky = EvalDataset(
        version="leaky",
        examples=(
            EvalExample(
                "a", "hi", "trivial_chat", "economy", "low", (), (), 0.6, "en", "t", "train", "g1"
            ),
            EvalExample(
                "b", "hello", "trivial_chat", "economy", "low", (), (), 0.6, "en", "t", "test", "g1"
            ),
        ),
    )
    with pytest.raises(ValueError, match="Group leakage"):
        leaky.verify_integrity()

    cls_report = evaluate_classifier_baseline(ds, split="test")
    assert cls_report.total > 0
    assert cls_report.accuracy_ci_95[0] <= cls_report.accuracy <= cls_report.accuracy_ci_95[1]

    rw_report = evaluate_query_rewriter(ds)
    assert rw_report.protected_segment_preservation_rate == 1.0
    assert rw_report.numeric_constraint_preservation_rate == 1.0
    assert rw_report.negation_preservation_rate == 1.0
    assert rw_report.harmful_rewrite_rate == 0.0
    assert rw_report.latency_p95_ms <= 5.0

    # Deterministic classifier latency p95 <= 2ms
    lats = []
    for ex in ds.examples:
        t0 = time.perf_counter()
        classify_query_intent([{"role": "user", "content": ex.prompt}])
        lats.append((time.perf_counter() - t0) * 1000.0)
    lats.sort()
    p95 = lats[min(len(lats) - 1, math.ceil(0.95 * len(lats)) - 1)]
    assert p95 <= 2.0


def test_pareto_frontier_operational_scorer_and_shadow_router() -> None:
    now = datetime.now(UTC)
    c_pareto = ExecutionCandidate(
        model_id="gpt-4o-mini",
        connection_id=uuid4(),
        connection_version=1,
        provider_code="openai",
        last_test_latency_ms=200,
        verified_at=now,
        benchmark_confidence_lb=0.88,
        benchmark_sample_count=100,
        benchmark_is_fresh=True,
    )
    c_prem = ExecutionCandidate(
        model_id="gpt-4o",
        connection_id=uuid4(),
        connection_version=1,
        provider_code="openai",
        last_test_latency_ms=800,
        verified_at=now,
        benchmark_confidence_lb=0.92,
        benchmark_sample_count=100,
        benchmark_is_fresh=True,
    )
    ranked = rank_execution_candidates(
        task="text_summary_qa",
        tier="balanced",
        candidates=[c_prem, c_pareto],
        weights=RoutingWeights(min_quality_score=0.85),
        now=now,
    )
    frontier = pareto_frontier(ranked)
    assert len(frontier) == 2
    comp = compare_routing_baselines(ranked)
    assert comp.cost_savings_vs_premium_pct > 0.0

    # Operational scorer: cold-start None below min_samples, ignores cancellations
    tracker = OperationalTelemetryTracker(min_samples=3, max_entries=2)
    tracker.record_outcome("c1", latency_ms=100.0, success=True)
    tracker.record_outcome("c1", latency_ms=100.0, client_cancelled=True)
    assert tracker.get_metrics("c1") is None
    tracker.record_outcome("c1", latency_ms=120.0, success=True)
    tracker.record_outcome("c1", latency_ms=140.0, success=True)
    stats = tracker.get_metrics("c1")
    assert stats is not None and stats.sample_count == 3

    # Shadow router & config rollback
    cfg_v1 = RankingConfig(version="v1", weights=RoutingWeights(quality=0.4, cost=0.25))
    cfg_v2 = RankingConfig(
        version="v2", weights=RoutingWeights(quality=0.8, cost=0.05), pareto_enabled=False
    )
    sr = ShadowRouter(cfg_v1)
    sr.register_config(cfg_v2, set_shadow=True)
    shadow = sr.evaluate_shadow(
        task="text_summary_qa",
        tier="balanced",
        candidates=[c_prem, c_pareto],
        active_selected=ranked[0],
    )
    assert shadow is not None and shadow.shadow_version == "v2"
    sr.promote_version("v2")
    assert sr.active_config.version == "v2"
    sr.rollback_to("v1")
    assert sr.active_config.version == "v1"
