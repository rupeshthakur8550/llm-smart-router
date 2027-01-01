import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi import HTTPException
from sqlalchemy import create_engine, text

from llm_playground.api.base import DiscoveredModel, ProviderError
from llm_playground.config import Settings
from llm_playground.dao.base import (
    CapabilityVerificationRecord,
    ConnectionDAO,
    ConnectionRecord,
    InMemoryDAO,
    ModelBenchmarkRecord,
    PolicyScopeRecord,
    VirtualKeyRecord,
)
from llm_playground.dao.postgres_dao import PostgresDAO
from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database
from llm_playground.db.postgres import EXPECTED_POSTGRES_SCHEMA_REVISION, PostgresDatabase
from llm_playground.governance import resolve_effective_policy
from llm_playground.helpers.security import CredentialCipher
from llm_playground.intelligence.model_ranker import RoutingWeights
from llm_playground.intelligence.operational_scorer import OperationalTelemetryTracker
from llm_playground.intelligence.shadow_router import RankingConfig, ShadowRouter
from llm_playground.routers.completions import _load_policy_scopes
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
    db_name = f"llmp_p4pol_{uuid4().hex[:10]}"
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
def pol_dao(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[ConnectionDAO]:
    if request.param == "sqlite":
        db = Database(str(tmp_path / "pol.db"))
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


def test_policy_scopes_persistence_and_hierarchical_intersection(pol_dao: ConnectionDAO) -> None:
    now = datetime.now(UTC)
    pol_dao.upsert_policy_scope(
        PolicyScopeRecord(
            scope_type="platform",
            scope_id="platform",
            allowed_models=("gpt-4o-mini", "gpt-4o"),
            allowed_routing_profiles=("auto", "economy"),
            max_output_tokens=1000,
            force_prompt_policy="concise",
            updated_at=now,
        )
    )
    pol_dao.upsert_policy_scope(
        PolicyScopeRecord(
            scope_type="tenant",
            scope_id="default",
            allowed_models=("gpt-4o-mini",),
            max_output_tokens=500,
            updated_at=now,
        )
    )
    pol_dao.upsert_policy_scope(
        PolicyScopeRecord(
            scope_type="project",
            scope_id="default",
            allow_caching=False,
            updated_at=now,
        )
    )

    p, t, pr = _load_policy_scopes(pol_dao, "default", "default")
    key = VirtualKeyRecord(
        id=uuid4(),
        name="k",
        key_prefix="llmp_1234",
        key_hash="h",
        tenant_id="default",
        project_id="default",
        owner_user_id="u",
        allowed_models=None,
        allowed_providers=None,
        max_tokens_budget=None,
        tokens_used=0,
        max_cost_micro_usd=None,
        cost_used_micro_usd=0,
        reserved_cost_micro_usd=0,
        rpm_limit=None,
        burst_capacity=None,
        per_user_token_budget=None,
        per_user_rpm_limit=None,
        is_active=True,
        revoked_at=None,
        expires_at=None,
        created_at=now,
        updated_at=now,
    )
    eff = resolve_effective_policy(
        key_record=key,
        requested_prompt_policy="raw",
        requested_routing_profile="auto",
        platform_policy=p,
        tenant_policy=t,
        project_policy=pr,
    )
    assert eff.allowed_models == ("gpt-4o-mini",)
    assert eff.max_output_tokens == 500
    assert eff.prompt_policy == "concise"
    assert eff.allow_caching is False

    with pytest.raises(HTTPException) as exc_info:
        resolve_effective_policy(
            key_record=key,
            requested_routing_profile="reasoning",
            platform_policy=p,
            tenant_policy=t,
            project_policy=pr,
        )
    assert exc_info.value.status_code == 403


def test_alembic_0003_p4_policies_upgrade() -> None:
    pg_url = _get_live_pg_url()
    if pg_url is None:
        pytest.skip("Live PostgreSQL not available")

    try:
        cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
        cfg.set_main_option("sqlalchemy.url", pg_url)
        command.upgrade(cfg, "head")
        pg = PostgresDatabase(pg_url, auto_create_schema=False)
        try:
            ok, rev = pg.verify_schema_revision(EXPECTED_POSTGRES_SCHEMA_REVISION)
            assert ok is True and rev == "0003_p4_policies"
        finally:
            pg.close()
    finally:
        _drop_pg_db(pg_url)


def test_inference_service_wires_operational_telemetry_pareto_and_shadow_router() -> None:
    import asyncio

    dao = InMemoryDAO()
    settings = Settings(encryption_key="p4-wire-key", allow_private_base_urls=True)
    cipher = CredentialCipher(settings.encryption_key)
    conn_svc = ConnectionService(dao=dao, cipher=cipher, settings=settings)
    tracker = OperationalTelemetryTracker(min_samples=2)
    shadow = ShadowRouter(RankingConfig(version="v1", weights=RoutingWeights()))
    shadow.register_config(
        RankingConfig(version="v2", weights=RoutingWeights(quality=0.8, cost=0.1)),
        set_shadow=True,
    )
    inf_svc = InferenceService(
        dao=dao,
        connection_service=conn_svc,
        settings=settings,
        operational_tracker=tracker,
        shadow_router=shadow,
        use_pareto=True,
    )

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
    dao.upsert_models(
        conn,
        [
            DiscoveredModel(model_id="gpt-4o-mini", display_name="Mini"),
            DiscoveredModel(model_id="gpt-4o", display_name="4o"),
        ],
    )
    for mid in ("gpt-4o-mini", "gpt-4o"):
        dao.update_model_access_status(cid, mid, "VERIFIED", latency_ms=20)
        dao.upsert_capability_verification(
            CapabilityVerificationRecord(
                id=uuid4(),
                connection_id=cid,
                connection_version=1,
                model_id=mid,
                capability="chat",
                status="VERIFIED",
                verified_at=now,
                expires_at=now + timedelta(hours=1),
                latency_ms=20,
            )
        )
        dao.upsert_benchmark_result(
            ModelBenchmarkRecord(
                id=uuid4(),
                model_id=mid,
                model_version="v1",
                connection_id="",
                task_type="text_summary_qa",
                complexity_level="low",
                dataset_version="2026-12-v1",
                evaluation_version="eval-v1",
                quality_score=0.95,
                confidence_lower_bound=0.88 if mid == "gpt-4o-mini" else 0.91,
                sample_count=100,
                success_rate=1.0,
                schema_compliance_rate=1.0,
                constraint_preservation_rate=1.0,
                input_tokens_avg=50,
                output_tokens_avg=50,
                cost_micro_usd_avg=20,
                latency_p50_ms=100,
                latency_p95_ms=200,
                evaluated_at=now,
                expires_at=now + timedelta(days=7),
            )
        )

    decision = inf_svc.resolve_route_decision(
        requested_model="auto",
        messages=[{"role": "user", "content": "Explain HTTP keep-alive briefly."}],
        tenant_id="default",
    )
    assert decision.model in ("gpt-4o-mini", "gpt-4o")
    assert len(shadow.recent_comparisons()) == 1

    # Operational telemetry records outcomes excluding 4xx validation errors
    asyncio.run(inf_svc._record_outcome(f"default:{cid}", None, latency_ms=42.0))
    asyncio.run(
        inf_svc._record_outcome(
            f"default:{cid}",
            ProviderError("bad req", status_code=400),
            latency_ms=10.0,
        )
    )
    asyncio.run(inf_svc._record_outcome(f"default:{cid}", None, latency_ms=58.0))
    stats = tracker.get_metrics(f"default:{cid}")
    assert stats is not None and stats.sample_count == 2
