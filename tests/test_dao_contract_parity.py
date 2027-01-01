import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from llm_playground.api.base import DiscoveredModel
from llm_playground.dao.base import (
    AuditEventRecord,
    CapabilityVerificationRecord,
    ConnectionDAO,
    ConnectionRecord,
    ProjectRecord,
    RevocationRequestRecord,
    TenantRecord,
    UsageLogRecord,
)
from llm_playground.dao.postgres_dao import PostgresDAO
from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database
from llm_playground.db.postgres import PostgresDatabase
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.schemas.keys import VirtualKeyCreateRequest
from llm_playground.services.governance_service import GovernanceService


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
def parity_dao(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[ConnectionDAO]:
    if request.param == "sqlite":
        db = Database(str(tmp_path / "parity.db"))
        try:
            yield SqliteDAO(db)
        finally:
            db.close()
        return

    pg_url = _get_live_pg_url()
    if pg_url is None:
        pytest.skip("Live PostgreSQL server not reachable in this environment.")
    pg_db = PostgresDatabase(pg_url)
    try:
        yield PostgresDAO(pg_db)
    finally:
        pg_db.close()
        _drop_pg_db(pg_url)


def test_dao_contract_parity_across_sqlite_and_postgres(parity_dao: ConnectionDAO) -> None:
    dao = parity_dao
    now = datetime.now(UTC)

    # 1. Tenant & project isolation
    dao.create_tenant(TenantRecord(id="t-1", name="Org 1", is_active=True, created_at=now))
    dao.create_project(
        ProjectRecord(id="p-1", tenant_id="t-1", name="Proj 1", is_active=True, created_at=now)
    )
    assert dao.get_tenant("t-1") is not None
    assert dao.get_project("p-1", tenant_id="default") is None
    assert dao.get_project("p-1", tenant_id="t-1") is not None

    # 2. Connection, model upsert, capability verification & invalidation
    cid = uuid4()
    conn = ConnectionRecord(
        id=cid,
        tenant_id="t-1",
        provider_code="openai",
        connection_name="Conn 1",
        base_url="https://api.openai.com/v1",
        encrypted_api_key="enc",
        masked_api_key="sk-...1",
        additional_config={"region": "us"},
        connection_status="connected",
        last_verified_at=now,
        created_at=now,
        updated_at=now,
    )
    dao.add_connection(conn)
    assert dao.get_connection(cid, tenant_id="default") is None
    assert dao.get_connection(cid, tenant_id="t-1") is not None

    dao.upsert_models(conn, [DiscoveredModel(model_id="gpt-4o-mini", display_name="mini")])
    dao.update_model_access_status(cid, "gpt-4o-mini", "VERIFIED", latency_ms=20, tenant_id="t-1")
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
            latency_ms=20,
        )
    )
    assert dao.list_capability_verifications([cid], "chat")[(cid, "gpt-4o-mini")].status == (
        "VERIFIED"
    )
    dao.invalidate_connection_models(cid, tenant_id="t-1")
    cap = dao.get_capability_verification(cid, "gpt-4o-mini", "chat")
    assert cap is not None and cap.status == "STALE"

    # 3. Virtual key, reservation CAS, settle_usage & reset_usage
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="parity")
    created = gov.create_key(
        VirtualKeyCreateRequest(
            name="Parity Key",
            tenant_id="t-1",
            project_id="p-1",
            max_cost_usd=1.0,
            max_tokens_budget=500,
        )
    )
    rec = gov.authenticate_key(created.api_key)
    res_id = dao.reserve_budget(
        rec.id, 1000, reserve_tokens=50, user_id="alice", request_id="parity_1"
    )
    assert res_id is not None
    assert dao.mark_reservation_in_flight(res_id) is True
    assert dao.mark_reservation_in_flight(res_id) is False

    dao.settle_usage(
        UsageLogRecord(
            id=uuid4(),
            request_id="parity_1",
            tenant_id="t-1",
            project_id="p-1",
            virtual_key_id=rec.id,
            user_id="alice",
            model="gpt-4o-mini",
            provider_code="openai",
            prompt_tokens=10,
            completion_tokens=15,
            total_tokens=25,
            reserved_cost_micro_usd=1000,
            actual_cost_micro_usd=250,
            price_version="2026-12-v1",
            status="success",
            created_at=now,
        ),
        reservation_id=res_id,
    )
    after = dao.get_virtual_key(rec.id, tenant_id="t-1")
    assert after is not None
    assert after.tokens_used == 25
    assert after.cost_used_micro_usd == 250
    assert after.reserved_tokens == 0
    assert after.reserved_cost_micro_usd == 0

    # 4. Revocation review & audit trail
    rev = RevocationRequestRecord(
        id=uuid4(),
        virtual_key_id=rec.id,
        requested_by="dev",
        reason="done",
        status="pending",
        reviewed_by=None,
        review_notes=None,
        created_at=now,
        reviewed_at=None,
    )
    dao.create_revocation_request(rev)
    rev.status = "approved"
    rev.reviewed_by = "admin"
    rev.reviewed_at = now
    after.is_active = False
    after.revoked_at = now
    assert dao.commit_revocation_review(
        rev,
        after,
        AuditEventRecord(
            id=uuid4(),
            tenant_id="t-1",
            actor_id="admin",
            action="virtual_key.revoked",
            resource_type="virtual_key",
            resource_id=str(rec.id),
            before_state={"is_active": True},
            after_state={"is_active": False},
            request_id="parity-rev",
            created_at=now,
        ),
        tenant_id="t-1",
    )
    assert len(dao.list_audit_events(tenant_id="t-1")) >= 1
