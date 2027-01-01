import json
import random
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import TypeVar
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.engine import Connection, RowMapping
from sqlalchemy.exc import DBAPIError

from llm_playground.api.base import DiscoveredModel
from llm_playground.dao.base import (
    AuditEventRecord,
    CapabilityVerificationRecord,
    ConnectionRecord,
    ModelBenchmarkRecord,
    ModelRecord,
    PolicyScopeRecord,
    ProjectRecord,
    RevocationRequestRecord,
    TenantRecord,
    UsageLogRecord,
    VirtualKeyRecord,
)
from llm_playground.db.database import provider_uuid
from llm_playground.db.postgres import PostgresDatabase


def _dt(val: object) -> datetime | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val if val.tzinfo else val.replace(tzinfo=UTC)
    return datetime.fromisoformat(str(val))


def _json_val(val: object, default: object) -> object:
    if val is None:
        return default
    if isinstance(val, (dict, list)):
        return val
    return json.loads(str(val))


def _row_to_tenant(row: RowMapping) -> TenantRecord:
    return TenantRecord(
        id=str(row["id"]),
        name=str(row["name"]),
        is_active=bool(row["is_active"]),
        created_at=_dt(row["created_at"]) or datetime.now(UTC),
    )


def _row_to_project(row: RowMapping) -> ProjectRecord:
    return ProjectRecord(
        id=str(row["id"]),
        tenant_id=str(row["tenant_id"]),
        name=str(row["name"]),
        is_active=bool(row["is_active"]),
        created_at=_dt(row["created_at"]) or datetime.now(UTC),
    )


def _row_to_connection(row: RowMapping) -> ConnectionRecord:
    return ConnectionRecord(
        id=UUID(str(row["id"])),
        tenant_id=str(row["tenant_id"]),
        provider_code=str(row["provider_code"]),
        connection_name=str(row["connection_name"]),
        base_url=row["base_url"],
        encrypted_api_key=str(row["encrypted_api_key"]),
        masked_api_key=str(row["masked_api_key"]),
        additional_config=_json_val(row["additional_config"], {}),  # type: ignore[arg-type]
        connection_status=str(row["connection_status"]),
        connection_version=int(row["connection_version"]),
        last_verified_at=_dt(row["last_verified_at"]),
        created_at=_dt(row["created_at"]) or datetime.now(UTC),
        updated_at=_dt(row["updated_at"]) or datetime.now(UTC),
    )


def _row_to_model(row: RowMapping) -> ModelRecord:
    return ModelRecord(
        id=UUID(str(row["id"])),
        connection_id=UUID(str(row["connection_id"])),
        provider_code=str(row["provider_code"]),
        model_id=str(row["model_id"]),
        display_name=str(row["display_name"]),
        model_type=str(row["model_type"]),
        context_window=row["context_window"],
        capabilities=_json_val(row["capabilities"], {}),  # type: ignore[arg-type]
        access_status=str(row["access_status"]),
        is_enabled=bool(row["is_enabled"]),
        metadata=_json_val(row["metadata"], {}),  # type: ignore[arg-type]
        last_test_latency_ms=row["last_test_latency_ms"],
        last_tested_at=_dt(row["last_tested_at"]),
        last_synced_at=_dt(row["last_synced_at"]) or datetime.now(UTC),
    )


def _row_to_cap(row: RowMapping) -> CapabilityVerificationRecord:
    return CapabilityVerificationRecord(
        id=UUID(str(row["id"])),
        connection_id=UUID(str(row["connection_id"])),
        connection_version=int(row["connection_version"]),
        model_id=str(row["model_id"]),
        capability=str(row["capability"]),
        status=str(row["status"]),
        verified_at=_dt(row["verified_at"]),
        expires_at=_dt(row["expires_at"]),
        probe_version=str(row["probe_version"]),
        latency_ms=row["latency_ms"],
        failure_code=row["failure_code"],
    )


def _row_to_virtual_key(row: RowMapping) -> VirtualKeyRecord:
    return VirtualKeyRecord(
        id=UUID(str(row["id"])),
        tenant_id=str(row["tenant_id"]),
        project_id=str(row["project_id"]),
        owner_user_id=str(row["owner_user_id"]),
        name=str(row["name"]),
        key_prefix=str(row["key_prefix"]),
        key_hash=str(row["key_hash"]),
        previous_key_hash=row["previous_key_hash"],
        previous_key_expires_at=_dt(row["previous_key_expires_at"]),
        allowed_models=_json_val(row["allowed_models"], []),  # type: ignore[arg-type]
        allowed_providers=_json_val(row["allowed_providers"], []),  # type: ignore[arg-type]
        max_tokens_budget=row["max_tokens_budget"],
        tokens_used=int(row["tokens_used"]),
        reserved_tokens=int(row["reserved_tokens"]),
        max_cost_micro_usd=row["max_cost_micro_usd"],
        cost_used_micro_usd=int(row["cost_used_micro_usd"]),
        reserved_cost_micro_usd=int(row["reserved_cost_micro_usd"]),
        rpm_limit=row["rpm_limit"],
        tpm_limit=row["tpm_limit"],
        burst_capacity=row["burst_capacity"],
        max_concurrent_requests=row["max_concurrent_requests"],
        max_input_tokens=row["max_input_tokens"],
        max_output_tokens=row["max_output_tokens"],
        per_user_rpm_limit=row["per_user_rpm_limit"],
        per_user_token_budget=row["per_user_token_budget"],
        prompt_policy=str(row["prompt_policy"]),
        is_active=bool(row["is_active"]),
        expires_at=_dt(row["expires_at"]),
        revoked_at=_dt(row["revoked_at"]),
        created_at=_dt(row["created_at"]) or datetime.now(UTC),
        updated_at=_dt(row["updated_at"]) or datetime.now(UTC),
    )


def _row_to_usage_log(row: RowMapping) -> UsageLogRecord:
    return UsageLogRecord(
        id=UUID(str(row["id"])),
        request_id=str(row["request_id"]),
        tenant_id=str(row["tenant_id"]),
        project_id=str(row["project_id"]),
        virtual_key_id=UUID(str(row["virtual_key_id"])),
        user_id=str(row["user_id"]),
        model=str(row["model"]),
        provider_code=str(row["provider_code"]),
        prompt_tokens=int(row["prompt_tokens"]),
        completion_tokens=int(row["completion_tokens"]),
        total_tokens=int(row["total_tokens"]),
        reserved_cost_micro_usd=int(row["reserved_cost_micro_usd"]),
        actual_cost_micro_usd=int(row["actual_cost_micro_usd"]),
        price_version=str(row["price_version"]),
        status=str(row["status"]),
        created_at=_dt(row["created_at"]) or datetime.now(UTC),
    )


def _row_to_revocation(row: RowMapping) -> RevocationRequestRecord:
    return RevocationRequestRecord(
        id=UUID(str(row["id"])),
        virtual_key_id=UUID(str(row["virtual_key_id"])),
        requested_by=str(row["requested_by"]),
        reason=str(row["reason"]),
        status=str(row["status"]),
        reviewed_by=row["reviewed_by"],
        review_notes=row["review_notes"],
        created_at=_dt(row["created_at"]) or datetime.now(UTC),
        reviewed_at=_dt(row["reviewed_at"]),
    )


def _row_to_audit_event(row: RowMapping) -> AuditEventRecord:
    return AuditEventRecord(
        id=UUID(str(row["id"])),
        tenant_id=str(row["tenant_id"]),
        actor_id=str(row["actor_id"]),
        action=str(row["action"]),
        resource_type=str(row["resource_type"]),
        resource_id=str(row["resource_id"]),
        before_state=_json_val(row["before_state"], None),  # type: ignore[arg-type]
        after_state=_json_val(row["after_state"], None),  # type: ignore[arg-type]
        request_id=str(row["request_id"]),
        created_at=_dt(row["created_at"]) or datetime.now(UTC),
    )


class PostgresDAO:
    """PostgreSQL implementation of `ConnectionDAO` using SQLAlchemy 2.x Core.

    Lock ordering invariant across financial transactions:
    always lock `virtual_keys` BEFORE `usage_reservations` to prevent deadlocks.
    """

    _T = TypeVar("_T")

    def __init__(self, db: PostgresDatabase) -> None:
        self._db = db

    def _run_tx(self, fn: Callable[[Connection], _T], *, max_attempts: int = 3) -> _T:
        """Execute a transaction with bounded retry on deadlock (40P01) or serialization (40001)."""
        for attempt in range(max_attempts):
            try:
                with self._db.engine.begin() as conn:
                    return fn(conn)
            except DBAPIError as exc:
                sqlstate = getattr(exc.orig, "sqlstate", None)
                if sqlstate in ("40P01", "40001") and attempt + 1 < max_attempts:
                    time.sleep(0.01 * (2**attempt) + random.uniform(0.0, 0.01))
                    continue
                raise
        raise RuntimeError("Unreachable transaction retry exit.")

    def create_tenant(self, tenant: TenantRecord) -> TenantRecord:
        with self._db.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO tenants (id, name, is_active, created_at) "
                    "VALUES (:id, :name, :active, :created)"
                ),
                {
                    "id": tenant.id,
                    "name": tenant.name,
                    "active": tenant.is_active,
                    "created": tenant.created_at,
                },
            )
        return tenant

    def get_tenant(self, tenant_id: str) -> TenantRecord | None:
        with self._db.engine.connect() as conn:
            row = (
                conn.execute(
                    text("SELECT * FROM tenants WHERE id = :id"),
                    {"id": tenant_id},
                )
                .mappings()
                .fetchone()
            )
        return _row_to_tenant(row) if row else None

    def list_tenants(self, *, tenant_id: str | None = None) -> list[TenantRecord]:
        with self._db.engine.connect() as conn:
            if tenant_id is not None:
                rows = (
                    conn.execute(
                        text("SELECT * FROM tenants WHERE id = :tid ORDER BY created_at"),
                        {"tid": tenant_id},
                    )
                    .mappings()
                    .fetchall()
                )
            else:
                rows = (
                    conn.execute(text("SELECT * FROM tenants ORDER BY created_at"))
                    .mappings()
                    .fetchall()
                )
        return [_row_to_tenant(r) for r in rows]

    def create_project(self, project: ProjectRecord) -> ProjectRecord:
        with self._db.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO projects (id, tenant_id, name, is_active, created_at) "
                    "VALUES (:id, :tid, :name, :active, :created)"
                ),
                {
                    "id": project.id,
                    "tid": project.tenant_id,
                    "name": project.name,
                    "active": project.is_active,
                    "created": project.created_at,
                },
            )
        return project

    def get_project(self, project_id: str, *, tenant_id: str | None = None) -> ProjectRecord | None:
        with self._db.engine.connect() as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT * FROM projects WHERE id = :id "
                        "AND (CAST(:tid AS TEXT) IS NULL OR tenant_id = :tid)"
                    ),
                    {"id": project_id, "tid": tenant_id},
                )
                .mappings()
                .fetchone()
            )
        return _row_to_project(row) if row else None

    def list_projects(self, tenant_id: str) -> list[ProjectRecord]:
        with self._db.engine.connect() as conn:
            rows = (
                conn.execute(
                    text("SELECT * FROM projects WHERE tenant_id = :tid ORDER BY created_at"),
                    {"tid": tenant_id},
                )
                .mappings()
                .fetchall()
            )
        return [_row_to_project(r) for r in rows]

    def add_connection(self, record: ConnectionRecord) -> ConnectionRecord:
        with self._db.engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO llm_connections (
                        id, tenant_id, user_id, provider_id, provider_code, connection_name,
                        base_url, encrypted_api_key, masked_api_key, additional_config,
                        connection_status, connection_version, last_verified_at,
                        created_at, updated_at
                    ) VALUES (
                        :id, :tid, NULL, :pid, :pcode, :cname,
                        :url, :enc, :mask, CAST(:cfg AS jsonb),
                        :status, :cver, :lver, :created, :updated
                    )
                    """
                ),
                {
                    "id": str(record.id),
                    "tid": record.tenant_id,
                    "pid": provider_uuid(record.provider_code),
                    "pcode": record.provider_code,
                    "cname": record.connection_name,
                    "url": record.base_url,
                    "enc": record.encrypted_api_key,
                    "mask": record.masked_api_key,
                    "cfg": json.dumps(record.additional_config),
                    "status": record.connection_status,
                    "cver": record.connection_version,
                    "lver": record.last_verified_at,
                    "created": record.created_at,
                    "updated": record.updated_at,
                },
            )
        return record

    def update_connection(self, record: ConnectionRecord, *, tenant_id: str | None = None) -> bool:
        with self._db.engine.begin() as conn:
            res = conn.execute(
                text(
                    """
                    UPDATE llm_connections SET
                        connection_name = :cname,
                        base_url = :url,
                        encrypted_api_key = :enc,
                        masked_api_key = :mask,
                        additional_config = CAST(:cfg AS jsonb),
                        connection_status = :status,
                        connection_version = :cver,
                        last_verified_at = :lver,
                        updated_at = :updated
                    WHERE id = :id AND (CAST(:tid AS TEXT) IS NULL OR tenant_id = :tid)
                    """
                ),
                {
                    "cname": record.connection_name,
                    "url": record.base_url,
                    "enc": record.encrypted_api_key,
                    "mask": record.masked_api_key,
                    "cfg": json.dumps(record.additional_config),
                    "status": record.connection_status,
                    "cver": record.connection_version,
                    "lver": record.last_verified_at,
                    "updated": record.updated_at,
                    "id": str(record.id),
                    "tid": tenant_id,
                },
            )
            return res.rowcount > 0

    def get_connection(
        self, connection_id: UUID, *, tenant_id: str | None = None
    ) -> ConnectionRecord | None:
        with self._db.engine.connect() as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT * FROM llm_connections WHERE id = :id "
                        "AND (CAST(:tid AS TEXT) IS NULL OR tenant_id = :tid)"
                    ),
                    {"id": str(connection_id), "tid": tenant_id},
                )
                .mappings()
                .fetchone()
            )
        return _row_to_connection(row) if row else None

    def list_connections(self, *, tenant_id: str | None = None) -> list[ConnectionRecord]:
        with self._db.engine.connect() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT * FROM llm_connections "
                        "WHERE (CAST(:tid AS TEXT) IS NULL OR tenant_id = :tid) "
                        "ORDER BY created_at"
                    ),
                    {"tid": tenant_id},
                )
                .mappings()
                .fetchall()
            )
        return [_row_to_connection(r) for r in rows]

    def delete_connection(self, connection_id: UUID, *, tenant_id: str | None = None) -> bool:
        with self._db.engine.begin() as conn:
            res = conn.execute(
                text(
                    "DELETE FROM llm_connections WHERE id = :id "
                    "AND (CAST(:tid AS TEXT) IS NULL OR tenant_id = :tid)"
                ),
                {"id": str(connection_id), "tid": tenant_id},
            )
            return res.rowcount > 0

    def upsert_models(
        self,
        connection: ConnectionRecord,
        discovered: list[DiscoveredModel],
    ) -> list[ModelRecord]:
        now = datetime.now(UTC)
        out: list[ModelRecord] = []
        with self._db.engine.begin() as conn:
            for item in discovered:
                mid = uuid4()
                conn.execute(
                    text(
                        """
                        INSERT INTO llm_models (
                            id, connection_id, provider_code, model_id, display_name,
                            model_type, context_window, capabilities, is_enabled,
                            access_status, last_tested_at, last_test_latency_ms,
                            last_synced_at
                        ) VALUES (
                            :id, :cid, :pcode, :mid, :dname,
                            :mtype, :ctx, CAST(:caps AS jsonb), TRUE,
                            'UNVERIFIED', NULL, NULL,
                            :now
                        )
                        ON CONFLICT (connection_id, model_id) DO UPDATE SET
                            display_name = EXCLUDED.display_name,
                            model_type = EXCLUDED.model_type,
                            context_window = EXCLUDED.context_window,
                            capabilities = EXCLUDED.capabilities,
                            last_synced_at = EXCLUDED.last_synced_at
                        """
                    ),
                    {
                        "id": str(mid),
                        "cid": str(connection.id),
                        "pcode": connection.provider_code,
                        "mid": item.model_id,
                        "dname": item.display_name,
                        "mtype": item.model_type,
                        "ctx": item.context_window,
                        "caps": json.dumps(item.capabilities),
                        "now": now,
                    },
                )
                row = (
                    conn.execute(
                        text(
                            "SELECT * FROM llm_models "
                            "WHERE connection_id = :cid AND model_id = :mid"
                        ),
                        {"cid": str(connection.id), "mid": item.model_id},
                    )
                    .mappings()
                    .fetchone()
                )
                if row is None:
                    raise RuntimeError(f"Failed to load upserted model {item.model_id}")
                out.append(_row_to_model(row))
        return out

    def invalidate_connection_models(
        self, connection_id: UUID, *, tenant_id: str | None = None
    ) -> int:
        now = datetime.now(UTC)
        with self._db.engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE llm_connections SET connection_version = connection_version + 1, "
                    "updated_at = :now WHERE id = :cid "
                    "AND (CAST(:tid AS TEXT) IS NULL OR tenant_id = :tid)"
                ),
                {"cid": str(connection_id), "tid": tenant_id, "now": now},
            )
            res = conn.execute(
                text(
                    "UPDATE llm_models SET access_status = 'UNVERIFIED' WHERE connection_id = :cid"
                ),
                {"cid": str(connection_id)},
            )
            conn.execute(
                text(
                    "UPDATE model_capability_verifications SET status = 'STALE' "
                    "WHERE connection_id = :cid"
                ),
                {"cid": str(connection_id)},
            )
            return res.rowcount

    def update_model_access_status(
        self,
        connection_id: UUID,
        model_id: str,
        status: str,
        *,
        latency_ms: int | None = None,
        tenant_id: str | None = None,
    ) -> bool:
        now = datetime.now(UTC)
        with self._db.engine.begin() as conn:
            res = conn.execute(
                text(
                    """
                    UPDATE llm_models m SET
                        access_status = :status,
                        last_tested_at = :now,
                        last_test_latency_ms = COALESCE(:lat, m.last_test_latency_ms)
                    FROM llm_connections c
                    WHERE m.connection_id = c.id
                      AND m.connection_id = :cid
                      AND m.model_id = :mid
                      AND (CAST(:tid AS TEXT) IS NULL OR c.tenant_id = :tid)
                    """
                ),
                {
                    "status": status,
                    "now": now,
                    "lat": latency_ms,
                    "cid": str(connection_id),
                    "mid": model_id,
                    "tid": tenant_id,
                },
            )
            return res.rowcount > 0

    def upsert_capability_verification(
        self,
        record: CapabilityVerificationRecord,
    ) -> CapabilityVerificationRecord:
        with self._db.engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO model_capability_verifications (
                        id, connection_id, connection_version, model_id, capability,
                        status, verified_at, expires_at, probe_version, latency_ms, failure_code
                    ) VALUES (
                        :id, :cid, :cver, :mid, :cap,
                        :status, :vat, :eat, :pver, :lat, :fcode
                    )
                    ON CONFLICT (connection_id, model_id, capability) DO UPDATE SET
                        connection_version = EXCLUDED.connection_version,
                        status = EXCLUDED.status,
                        verified_at = EXCLUDED.verified_at,
                        expires_at = EXCLUDED.expires_at,
                        probe_version = EXCLUDED.probe_version,
                        latency_ms = EXCLUDED.latency_ms,
                        failure_code = EXCLUDED.failure_code
                    """
                ),
                {
                    "id": str(record.id),
                    "cid": str(record.connection_id),
                    "cver": record.connection_version,
                    "mid": record.model_id,
                    "cap": record.capability,
                    "status": record.status,
                    "vat": record.verified_at,
                    "eat": record.expires_at,
                    "pver": record.probe_version,
                    "lat": record.latency_ms,
                    "fcode": record.failure_code,
                },
            )
        return record

    def get_capability_verification(
        self,
        connection_id: UUID,
        model_id: str,
        capability: str,
    ) -> CapabilityVerificationRecord | None:
        with self._db.engine.connect() as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT * FROM model_capability_verifications "
                        "WHERE connection_id = :cid AND model_id = :mid AND capability = :cap"
                    ),
                    {"cid": str(connection_id), "mid": model_id, "cap": capability},
                )
                .mappings()
                .fetchone()
            )
        return _row_to_cap(row) if row else None

    def list_capability_verifications(
        self,
        connection_ids: list[UUID],
        capability: str,
    ) -> dict[tuple[UUID, str], CapabilityVerificationRecord]:
        if not connection_ids:
            return {}
        with self._db.engine.connect() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT * FROM model_capability_verifications "
                        "WHERE capability = :cap AND connection_id = ANY(:cids)"
                    ),
                    {"cap": capability, "cids": [str(cid) for cid in connection_ids]},
                )
                .mappings()
                .fetchall()
            )
        return {(UUID(str(r["connection_id"])), str(r["model_id"])): _row_to_cap(r) for r in rows}

    def list_models(
        self,
        connection_id: UUID | None = None,
        *,
        tenant_id: str | None = None,
    ) -> list[ModelRecord]:
        with self._db.engine.connect() as conn:
            if connection_id is not None:
                rows = (
                    conn.execute(
                        text(
                            "SELECT m.* FROM llm_models m "
                            "JOIN llm_connections c ON c.id = m.connection_id "
                            "WHERE m.connection_id = :cid "
                            "AND (CAST(:tid AS TEXT) IS NULL OR c.tenant_id = :tid) "
                            "ORDER BY m.model_id"
                        ),
                        {"cid": str(connection_id), "tid": tenant_id},
                    )
                    .mappings()
                    .fetchall()
                )
            elif tenant_id is not None:
                rows = (
                    conn.execute(
                        text(
                            "SELECT m.* FROM llm_models m "
                            "JOIN llm_connections c ON c.id = m.connection_id "
                            "WHERE c.tenant_id = :tid ORDER BY m.provider_code, m.model_id"
                        ),
                        {"tid": tenant_id},
                    )
                    .mappings()
                    .fetchall()
                )
            else:
                rows = (
                    conn.execute(text("SELECT * FROM llm_models ORDER BY provider_code, model_id"))
                    .mappings()
                    .fetchall()
                )
        return [_row_to_model(r) for r in rows]

    def get_model(self, connection_id: UUID, model_id: str) -> ModelRecord | None:
        with self._db.engine.connect() as conn:
            row = (
                conn.execute(
                    text("SELECT * FROM llm_models WHERE connection_id = :cid AND model_id = :mid"),
                    {"cid": str(connection_id), "mid": model_id},
                )
                .mappings()
                .fetchone()
            )
        return _row_to_model(row) if row else None

    def find_connection_for_model(
        self,
        model_id: str,
        *,
        tenant_id: str | None = None,
        allowed_providers: list[str] | None = None,
    ) -> ConnectionRecord | None:
        with self._db.engine.connect() as conn:
            rows = (
                conn.execute(
                    text(
                        """
                        SELECT c.* FROM llm_connections c
                        JOIN llm_models m ON m.connection_id = c.id
                        WHERE m.model_id = :mid AND m.is_enabled = TRUE
                          AND (CAST(:tid AS TEXT) IS NULL OR c.tenant_id = :tid)
                        ORDER BY CASE m.access_status WHEN 'VERIFIED' THEN 0 ELSE 1 END,
                                 c.created_at DESC
                        """
                    ),
                    {"mid": model_id, "tid": tenant_id},
                )
                .mappings()
                .fetchall()
            )
        for row in rows:
            if not allowed_providers or row["provider_code"] in allowed_providers:
                return _row_to_connection(row)
        return None

    def create_virtual_key(self, record: VirtualKeyRecord) -> VirtualKeyRecord:
        with self._db.engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO virtual_keys (
                        id, tenant_id, project_id, owner_user_id, name, key_prefix, key_hash,
                        previous_key_hash, previous_key_expires_at, allowed_models,
                        allowed_providers, max_tokens_budget, tokens_used, reserved_tokens,
                        max_cost_micro_usd, cost_used_micro_usd, reserved_cost_micro_usd,
                        rpm_limit, tpm_limit, burst_capacity, max_concurrent_requests,
                        max_input_tokens, max_output_tokens, per_user_rpm_limit,
                        per_user_token_budget, prompt_policy, is_active, expires_at,
                        revoked_at, created_at, updated_at
                    ) VALUES (
                        :id, :tid, :pid, :uid, :name, :prefix, :hash,
                        :phash, :pexp, CAST(:amod AS jsonb),
                        CAST(:aprov AS jsonb), :mtok, :tused, :rtok,
                        :mcost, :cused, :rcost,
                        :rpm, :tpm, :burst, :conc,
                        :min, :mout, :urpm,
                        :utok, :ppol, :active, :exp,
                        :rev, :created, :updated
                    )
                    """
                ),
                {
                    "id": str(record.id),
                    "tid": record.tenant_id,
                    "pid": record.project_id,
                    "uid": record.owner_user_id,
                    "name": record.name,
                    "prefix": record.key_prefix,
                    "hash": record.key_hash,
                    "phash": record.previous_key_hash,
                    "pexp": record.previous_key_expires_at,
                    "amod": json.dumps(record.allowed_models),
                    "aprov": json.dumps(record.allowed_providers),
                    "mtok": record.max_tokens_budget,
                    "tused": record.tokens_used,
                    "rtok": record.reserved_tokens,
                    "mcost": record.max_cost_micro_usd,
                    "cused": record.cost_used_micro_usd,
                    "rcost": record.reserved_cost_micro_usd,
                    "rpm": record.rpm_limit,
                    "tpm": record.tpm_limit,
                    "burst": record.burst_capacity,
                    "conc": record.max_concurrent_requests,
                    "min": record.max_input_tokens,
                    "mout": record.max_output_tokens,
                    "urpm": record.per_user_rpm_limit,
                    "utok": record.per_user_token_budget,
                    "ppol": record.prompt_policy,
                    "active": record.is_active,
                    "exp": record.expires_at,
                    "rev": record.revoked_at,
                    "created": record.created_at,
                    "updated": record.updated_at,
                },
            )
        return record

    def get_virtual_key(
        self, key_id: UUID, *, tenant_id: str | None = None
    ) -> VirtualKeyRecord | None:
        with self._db.engine.connect() as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT * FROM virtual_keys WHERE id = :id "
                        "AND (CAST(:tid AS TEXT) IS NULL OR tenant_id = :tid)"
                    ),
                    {"id": str(key_id), "tid": tenant_id},
                )
                .mappings()
                .fetchone()
            )
        return _row_to_virtual_key(row) if row else None

    def get_virtual_key_by_hash(self, key_hash: str) -> VirtualKeyRecord | None:
        with self._db.engine.connect() as conn:
            row = (
                conn.execute(
                    text("SELECT * FROM virtual_keys WHERE key_hash = :h"),
                    {"h": key_hash},
                )
                .mappings()
                .fetchone()
            )
        return _row_to_virtual_key(row) if row else None

    def get_virtual_key_by_any_hash(self, key_hash: str) -> VirtualKeyRecord | None:
        now = datetime.now(UTC)
        with self._db.engine.connect() as conn:
            row = (
                conn.execute(
                    text(
                        """
                        SELECT * FROM virtual_keys
                        WHERE key_hash = :h
                           OR (previous_key_hash = :h AND previous_key_expires_at > :now)
                        """
                    ),
                    {"h": key_hash, "now": now},
                )
                .mappings()
                .fetchone()
            )
        return _row_to_virtual_key(row) if row else None

    def list_virtual_keys(self, *, tenant_id: str | None = None) -> list[VirtualKeyRecord]:
        with self._db.engine.connect() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT * FROM virtual_keys "
                        "WHERE (CAST(:tid AS TEXT) IS NULL OR tenant_id = :tid) "
                        "ORDER BY created_at DESC"
                    ),
                    {"tid": tenant_id},
                )
                .mappings()
                .fetchall()
            )
        return [_row_to_virtual_key(r) for r in rows]

    def update_virtual_key(self, record: VirtualKeyRecord, *, tenant_id: str | None = None) -> bool:
        with self._db.engine.begin() as conn:
            res = conn.execute(
                text(
                    """
                    UPDATE virtual_keys SET
                        name = :name,
                        key_prefix = :prefix,
                        key_hash = :hash,
                        previous_key_hash = :phash,
                        previous_key_expires_at = :pexp,
                        allowed_models = CAST(:amod AS jsonb),
                        allowed_providers = CAST(:aprov AS jsonb),
                        max_tokens_budget = :mtok,
                        max_cost_micro_usd = :mcost,
                        rpm_limit = :rpm,
                        tpm_limit = :tpm,
                        burst_capacity = :burst,
                        max_concurrent_requests = :conc,
                        max_input_tokens = :min,
                        max_output_tokens = :mout,
                        per_user_rpm_limit = :urpm,
                        per_user_token_budget = :utok,
                        prompt_policy = :ppol,
                        is_active = :active,
                        expires_at = :exp,
                        revoked_at = :rev,
                        updated_at = :updated
                    WHERE id = :id AND (CAST(:tid AS TEXT) IS NULL OR tenant_id = :tid)
                    """
                ),
                {
                    "name": record.name,
                    "prefix": record.key_prefix,
                    "hash": record.key_hash,
                    "phash": record.previous_key_hash,
                    "pexp": record.previous_key_expires_at,
                    "amod": json.dumps(record.allowed_models),
                    "aprov": json.dumps(record.allowed_providers),
                    "mtok": record.max_tokens_budget,
                    "mcost": record.max_cost_micro_usd,
                    "rpm": record.rpm_limit,
                    "tpm": record.tpm_limit,
                    "burst": record.burst_capacity,
                    "conc": record.max_concurrent_requests,
                    "min": record.max_input_tokens,
                    "mout": record.max_output_tokens,
                    "urpm": record.per_user_rpm_limit,
                    "utok": record.per_user_token_budget,
                    "ppol": record.prompt_policy,
                    "active": record.is_active,
                    "exp": record.expires_at,
                    "rev": record.revoked_at,
                    "updated": record.updated_at,
                    "id": str(record.id),
                    "tid": tenant_id,
                },
            )
            return res.rowcount > 0

    def reset_usage(self, key_id: UUID, *, tenant_id: str | None = None) -> bool:
        now = datetime.now(UTC)
        with self._db.engine.begin() as conn:
            res = conn.execute(
                text(
                    """
                    UPDATE virtual_keys
                    SET tokens_used = 0, cost_used_micro_usd = 0, usage_reset_at = :now
                    WHERE id = :id AND (CAST(:tid AS TEXT) IS NULL OR tenant_id = :tid)
                    """
                ),
                {"now": now, "id": str(key_id), "tid": tenant_id},
            )
            return res.rowcount > 0

    def reserve_budget(
        self,
        key_id: UUID,
        amount_micro_usd: int,
        *,
        reserve_tokens: int = 0,
        user_id: str = "anonymous",
        request_id: str | None = None,
        ttl_seconds: int = 120,
    ) -> UUID | None:
        now = datetime.now(UTC)
        expires = now + timedelta(seconds=ttl_seconds)
        res_id = uuid4()
        req_id = request_id or str(uuid4())

        def _tx(conn: Connection) -> UUID | None:
            row = (
                conn.execute(
                    text("SELECT * FROM virtual_keys WHERE id = :id FOR UPDATE"),
                    {"id": str(key_id)},
                )
                .mappings()
                .fetchone()
            )
            if row is None or not row["is_active"] or row["revoked_at"] is not None:
                return None

            max_cost = row["max_cost_micro_usd"]
            if max_cost is not None and int(row["cost_used_micro_usd"]) + int(
                row["reserved_cost_micro_usd"]
            ) + amount_micro_usd > int(max_cost):
                return None

            max_tokens = row["max_tokens_budget"]
            if max_tokens is not None and int(row["tokens_used"]) + int(
                row["reserved_tokens"]
            ) + reserve_tokens > int(max_tokens):
                return None

            per_user_cap = row["per_user_token_budget"]
            if per_user_cap is not None:
                reset_at = row["usage_reset_at"]
                if reset_at is not None:
                    used_row = conn.execute(
                        text(
                            "SELECT COALESCE(SUM(total_tokens), 0) FROM usage_logs "
                            "WHERE virtual_key_id = :kid AND user_id = :uid AND created_at > :r"
                        ),
                        {"kid": str(key_id), "uid": user_id, "r": reset_at},
                    ).fetchone()
                else:
                    used_row = conn.execute(
                        text(
                            "SELECT COALESCE(SUM(total_tokens), 0) FROM usage_logs "
                            "WHERE virtual_key_id = :kid AND user_id = :uid"
                        ),
                        {"kid": str(key_id), "uid": user_id},
                    ).fetchone()
                pending_row = conn.execute(
                    text(
                        "SELECT COALESCE(SUM(reserved_tokens), 0) FROM usage_reservations "
                        "WHERE virtual_key_id = :kid AND user_id = :uid "
                        "AND status IN ('PENDING', 'IN_FLIGHT', 'UNCERTAIN') AND expires_at > :now"
                    ),
                    {"kid": str(key_id), "uid": user_id, "now": now},
                ).fetchone()
                user_used = int(used_row[0]) if used_row else 0
                user_pending = int(pending_row[0]) if pending_row else 0
                if user_used + user_pending + reserve_tokens > int(per_user_cap):
                    return None

            conn.execute(
                text(
                    """
                    UPDATE virtual_keys
                    SET reserved_cost_micro_usd = reserved_cost_micro_usd + :rcost,
                        reserved_tokens = reserved_tokens + :rtok
                    WHERE id = :kid
                    """
                ),
                {"rcost": amount_micro_usd, "rtok": reserve_tokens, "kid": str(key_id)},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO usage_reservations (
                        id, request_id, virtual_key_id, user_id, reserved_micro_usd,
                        reserved_tokens, status, created_at, expires_at
                    ) VALUES (
                        :id, :req_id, :kid, :uid, :rcost, :rtok, 'PENDING', :created, :exp
                    )
                    """
                ),
                {
                    "id": str(res_id),
                    "req_id": req_id,
                    "kid": str(key_id),
                    "uid": user_id,
                    "rcost": amount_micro_usd,
                    "rtok": reserve_tokens,
                    "created": now,
                    "exp": expires,
                },
            )
            return res_id

        return self._run_tx(_tx)

    def settle_usage(
        self,
        log: UsageLogRecord,
        *,
        reservation_id: UUID | None = None,
    ) -> None:
        def _tx(conn: Connection) -> None:
            if reservation_id is not None:
                # Single-CTE settlement: locks virtual_keys (vk) before usage_reservations (res),
                # inserts usage_logs (ins), and updates virtual_keys counters in 1 round-trip.
                conn.execute(
                    text(
                        """
                        WITH vk AS (
                            SELECT id, tenant_id, project_id
                            FROM virtual_keys WHERE id = :kid FOR UPDATE
                        ),
                        res AS (
                            UPDATE usage_reservations
                            SET status = CASE WHEN status = 'EXPIRED'
                                              THEN 'SETTLED_LATE' ELSE 'SETTLED' END
                            WHERE id = :rid
                              AND virtual_key_id = :kid
                              AND status IN ('PENDING', 'IN_FLIGHT', 'EXPIRED')
                              AND EXISTS (SELECT 1 FROM vk)
                            RETURNING request_id, user_id,
                                      CASE WHEN status = 'SETTLED_LATE' THEN 0
                                           ELSE reserved_micro_usd END AS reserved_micro_usd,
                                      CASE WHEN status = 'SETTLED_LATE' THEN 0
                                           ELSE reserved_tokens END AS reserved_tokens
                        ),
                        ins AS (
                            INSERT INTO usage_logs (
                                id, request_id, tenant_id, project_id, virtual_key_id, user_id,
                                model, provider_code, prompt_tokens, completion_tokens,
                                total_tokens, reserved_cost_micro_usd, actual_cost_micro_usd,
                                price_version, status, created_at
                            ) SELECT
                                :id, res.request_id, vk.tenant_id, vk.project_id,
                                vk.id, res.user_id,
                                :model, :pcode, :ptok, :ctok,
                                :ttok, :rcost, :acost,
                                :pver, :status, :created
                            FROM res CROSS JOIN vk
                            RETURNING id
                        )
                        UPDATE virtual_keys
                        SET tokens_used = virtual_keys.tokens_used + :ttok,
                            cost_used_micro_usd = virtual_keys.cost_used_micro_usd + :acost,
                            reserved_cost_micro_usd = GREATEST(
                                0,
                                virtual_keys.reserved_cost_micro_usd
                                - COALESCE((SELECT res.reserved_micro_usd FROM res), 0)
                            ),
                            reserved_tokens = GREATEST(
                                0,
                                virtual_keys.reserved_tokens
                                - COALESCE((SELECT res.reserved_tokens FROM res), 0)
                            )
                        FROM vk, ins
                        WHERE virtual_keys.id = vk.id
                        """
                    ),
                    {
                        "id": str(log.id),
                        "req_id": log.request_id,
                        "tid": log.tenant_id,
                        "pid": log.project_id,
                        "kid": str(log.virtual_key_id),
                        "uid": log.user_id,
                        "model": log.model,
                        "pcode": log.provider_code,
                        "ptok": log.prompt_tokens,
                        "ctok": log.completion_tokens,
                        "ttok": log.total_tokens,
                        "rcost": log.reserved_cost_micro_usd,
                        "acost": log.actual_cost_micro_usd,
                        "pver": log.price_version,
                        "status": log.status,
                        "created": log.created_at,
                        "rid": str(reservation_id),
                    },
                )
                return

            conn.execute(
                text("SELECT id FROM virtual_keys WHERE id = :kid FOR UPDATE"),
                {"kid": str(log.virtual_key_id)},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO usage_logs (
                        id, request_id, tenant_id, project_id, virtual_key_id, user_id,
                        model, provider_code, prompt_tokens, completion_tokens, total_tokens,
                        reserved_cost_micro_usd, actual_cost_micro_usd, price_version,
                        status, created_at
                    ) VALUES (
                        :id, :req_id, :tid, :pid, :kid, :uid,
                        :model, :pcode, :ptok, :ctok, :ttok,
                        :rcost, :acost, :pver, :status, :created
                    )
                    """
                ),
                {
                    "id": str(log.id),
                    "req_id": log.request_id,
                    "tid": log.tenant_id,
                    "pid": log.project_id,
                    "kid": str(log.virtual_key_id),
                    "uid": log.user_id,
                    "model": log.model,
                    "pcode": log.provider_code,
                    "ptok": log.prompt_tokens,
                    "ctok": log.completion_tokens,
                    "ttok": log.total_tokens,
                    "rcost": log.reserved_cost_micro_usd,
                    "acost": log.actual_cost_micro_usd,
                    "pver": log.price_version,
                    "status": log.status,
                    "created": log.created_at,
                },
            )
            conn.execute(
                text(
                    """
                    UPDATE virtual_keys
                    SET tokens_used = tokens_used + :ttok,
                        cost_used_micro_usd = cost_used_micro_usd + :acost,
                        reserved_cost_micro_usd = GREATEST(0, reserved_cost_micro_usd - :rcost),
                        reserved_tokens = GREATEST(0, reserved_tokens - :rtok)
                    WHERE id = :kid
                    """
                ),
                {
                    "ttok": log.total_tokens,
                    "acost": log.actual_cost_micro_usd,
                    "rcost": log.reserved_cost_micro_usd,
                    "rtok": log.total_tokens,
                    "kid": str(log.virtual_key_id),
                },
            )

        self._run_tx(_tx)

    def release_reservation(
        self,
        key_id: UUID,
        amount_micro_usd: int,
        *,
        reserve_tokens: int = 0,
        reservation_id: UUID | None = None,
    ) -> None:
        def _tx(conn: Connection) -> None:
            conn.execute(
                text("SELECT id FROM virtual_keys WHERE id = :kid FOR UPDATE"),
                {"kid": str(key_id)},
            )
            should_release = True
            rel_cost = amount_micro_usd
            rel_tokens = reserve_tokens
            if reservation_id is not None:
                row = (
                    conn.execute(
                        text(
                            "UPDATE usage_reservations SET status = 'RELEASED' "
                            "WHERE id = :rid AND status IN ('PENDING', 'IN_FLIGHT') "
                            "RETURNING reserved_micro_usd, reserved_tokens"
                        ),
                        {"rid": str(reservation_id)},
                    )
                    .mappings()
                    .fetchone()
                )
                if row is None:
                    should_release = False
                else:
                    rel_cost = int(row["reserved_micro_usd"])
                    rel_tokens = int(row["reserved_tokens"])
            if should_release:
                conn.execute(
                    text(
                        """
                        UPDATE virtual_keys
                        SET reserved_cost_micro_usd = GREATEST(0, reserved_cost_micro_usd - :rcost),
                            reserved_tokens = GREATEST(0, reserved_tokens - :rtok)
                        WHERE id = :kid
                        """
                    ),
                    {"rcost": rel_cost, "rtok": rel_tokens, "kid": str(key_id)},
                )

        self._run_tx(_tx)

    def mark_reservation_in_flight(self, reservation_id: UUID) -> bool:
        now = datetime.now(UTC)
        with self._db.engine.begin() as conn:
            res = conn.execute(
                text(
                    "UPDATE usage_reservations SET status = 'IN_FLIGHT' "
                    "WHERE id = :rid AND status = 'PENDING' AND expires_at > :now"
                ),
                {"rid": str(reservation_id), "now": now},
            )
            return res.rowcount > 0

    def mark_reservation_uncertain(self, reservation_id: UUID) -> bool:
        with self._db.engine.begin() as conn:
            res = conn.execute(
                text(
                    "UPDATE usage_reservations SET status = 'UNCERTAIN' "
                    "WHERE id = :rid AND status IN ('PENDING', 'IN_FLIGHT')"
                ),
                {"rid": str(reservation_id)},
            )
            return res.rowcount > 0

    def reconcile_uncertain_usage(
        self,
        reservation_id: UUID,
        *,
        reconciliation_id: UUID,
        model: str,
        provider_code: str,
        actual_tokens: int,
        actual_cost_micro_usd: int,
    ) -> bool:
        if actual_tokens < 0 or actual_cost_micro_usd < 0 or not model or not provider_code:
            raise ValueError("Verified usage and provider identity are required.")
        now = datetime.now(UTC)
        with self._db.engine.connect() as conn:
            key_lookup = conn.execute(
                text("SELECT virtual_key_id FROM usage_reservations WHERE id = :rid"),
                {"rid": str(reservation_id)},
            ).fetchone()
        if key_lookup is None:
            return False
        target_key_id = str(key_lookup[0])

        def _tx(conn: Connection) -> bool:
            # Lock parent virtual_keys row before child usage_reservations (deadlock-free order).
            krow = (
                conn.execute(
                    text("SELECT * FROM virtual_keys WHERE id = :kid FOR UPDATE"),
                    {"kid": target_key_id},
                )
                .mappings()
                .fetchone()
            )
            if krow is None:
                return False
            rrow = (
                conn.execute(
                    text(
                        "SELECT * FROM usage_reservations "
                        "WHERE id = :rid AND virtual_key_id = :kid FOR UPDATE"
                    ),
                    {"rid": str(reservation_id), "kid": target_key_id},
                )
                .mappings()
                .fetchone()
            )
            if rrow is None or rrow["status"] != "SETTLED_UNCERTAIN":
                return False
            original = (
                conn.execute(
                    text(
                        "SELECT created_at FROM usage_logs WHERE request_id = :req_id "
                        "AND status = 'settled_uncertain'"
                    ),
                    {"req_id": str(rrow["request_id"])},
                )
                .mappings()
                .fetchone()
            )
            if original is None:
                raise ValueError("Conservative settlement evidence is missing.")
            token_delta = actual_tokens - int(rrow["reserved_tokens"])
            cost_delta = actual_cost_micro_usd - int(rrow["reserved_micro_usd"])
            reset_at = krow["usage_reset_at"]
            current_epoch = reset_at is None or original["created_at"] > reset_at
            if current_epoch and (
                int(krow["tokens_used"]) + token_delta < 0
                or int(krow["cost_used_micro_usd"]) + cost_delta < 0
            ):
                raise ValueError("Reconciliation would underflow authoritative counters.")
            conn.execute(
                text(
                    """
                    INSERT INTO usage_logs (
                        id, request_id, tenant_id, project_id, virtual_key_id, user_id,
                        model, provider_code, prompt_tokens, completion_tokens,
                        total_tokens, reserved_cost_micro_usd, actual_cost_micro_usd,
                        price_version, status, created_at
                    ) VALUES (
                        :id, :req_id, :tid, :pid, :kid, :uid,
                        :model, :pcode, 0, :tdelta,
                        :tdelta, 0, :cdelta,
                        'verified_reconciliation', 'late_adjustment', :now
                    )
                    """
                ),
                {
                    "id": str(reconciliation_id),
                    "req_id": str(rrow["request_id"]),
                    "tid": str(krow["tenant_id"]),
                    "pid": str(krow["project_id"]),
                    "kid": str(rrow["virtual_key_id"]),
                    "uid": str(rrow["user_id"]),
                    "model": model,
                    "pcode": provider_code,
                    "tdelta": token_delta,
                    "cdelta": cost_delta,
                    "now": now,
                },
            )
            if current_epoch:
                conn.execute(
                    text(
                        "UPDATE virtual_keys SET tokens_used = tokens_used + :tdelta, "
                        "cost_used_micro_usd = cost_used_micro_usd + :cdelta WHERE id = :kid"
                    ),
                    {"tdelta": token_delta, "cdelta": cost_delta, "kid": str(krow["id"])},
                )
            conn.execute(
                text(
                    "UPDATE usage_reservations SET status = 'RECONCILED' "
                    "WHERE id = :rid AND status = 'SETTLED_UNCERTAIN'"
                ),
                {"rid": str(reservation_id)},
            )
            return True

        return self._run_tx(_tx)

    def expire_stale_reservations(self) -> int:
        now = datetime.now(UTC)
        with self._db.engine.connect() as conn:
            key_rows = conn.execute(
                text(
                    """
                    SELECT DISTINCT virtual_key_id
                    FROM usage_reservations
                    WHERE status IN ('PENDING', 'IN_FLIGHT', 'UNCERTAIN')
                      AND expires_at <= :now
                    ORDER BY virtual_key_id
                    """
                ),
                {"now": now},
            ).fetchall()

        total_expired = 0
        for (kid,) in key_rows:

            def _tx_key(conn: Connection, key_id: str = str(kid)) -> int:
                krow = (
                    conn.execute(
                        text(
                            """
                            SELECT id, tenant_id, project_id, max_cost_micro_usd,
                                   max_tokens_budget, per_user_token_budget
                            FROM virtual_keys
                            WHERE id = :kid
                            FOR UPDATE
                            """
                        ),
                        {"kid": key_id},
                    )
                    .mappings()
                    .fetchone()
                )
                if krow is None:
                    return 0
                rows = (
                    conn.execute(
                        text(
                            """
                            SELECT id, request_id, virtual_key_id, user_id,
                                   reserved_micro_usd, reserved_tokens, status
                            FROM usage_reservations
                            WHERE virtual_key_id = :kid
                              AND status IN ('PENDING', 'IN_FLIGHT', 'UNCERTAIN')
                              AND expires_at <= :now
                            ORDER BY id
                            FOR UPDATE SKIP LOCKED
                            """
                        ),
                        {"kid": key_id, "now": now},
                    )
                    .mappings()
                    .fetchall()
                )
                has_hard = (
                    krow["max_cost_micro_usd"] is not None
                    or krow["max_tokens_budget"] is not None
                    or krow["per_user_token_budget"] is not None
                )
                for row in rows:
                    if row["status"] in ("IN_FLIGHT", "UNCERTAIN") and has_hard:
                        conn.execute(
                            text(
                                """
                                UPDATE virtual_keys
                                SET cost_used_micro_usd = cost_used_micro_usd + :rcost,
                                    tokens_used = tokens_used + :rtok,
                                    reserved_cost_micro_usd = GREATEST(
                                        0, reserved_cost_micro_usd - :rcost
                                    ),
                                    reserved_tokens = GREATEST(0, reserved_tokens - :rtok)
                                WHERE id = :kid
                                """
                            ),
                            {
                                "rcost": int(row["reserved_micro_usd"]),
                                "rtok": int(row["reserved_tokens"]),
                                "kid": key_id,
                            },
                        )
                        if int(row["reserved_tokens"]) > 0 or int(row["reserved_micro_usd"]) > 0:
                            conn.execute(
                                text(
                                    """
                                    INSERT INTO usage_logs (
                                        id, request_id, tenant_id, project_id, virtual_key_id,
                                        user_id, model, provider_code, prompt_tokens,
                                        completion_tokens, total_tokens, reserved_cost_micro_usd,
                                        actual_cost_micro_usd, price_version, status, created_at
                                    ) VALUES (
                                        :id, :req_id, :tid, :pid, :kid, :uid,
                                        'unknown', '', :rtok, 0,
                                        :rtok, :rcost, :rcost,
                                        'reconciled', 'settled_uncertain', :now
                                    )
                                    """
                                ),
                                {
                                    "id": str(uuid4()),
                                    "req_id": str(row["request_id"]),
                                    "tid": str(krow["tenant_id"]),
                                    "pid": str(krow["project_id"]),
                                    "kid": key_id,
                                    "uid": str(row["user_id"]),
                                    "rtok": int(row["reserved_tokens"]),
                                    "rcost": int(row["reserved_micro_usd"]),
                                    "now": now,
                                },
                            )
                        conn.execute(
                            text(
                                "UPDATE usage_reservations SET status = 'SETTLED_UNCERTAIN' "
                                "WHERE id = :rid"
                            ),
                            {"rid": str(row["id"])},
                        )
                    else:
                        conn.execute(
                            text(
                                """
                                UPDATE virtual_keys
                                SET reserved_cost_micro_usd = GREATEST(
                                        0, reserved_cost_micro_usd - :rcost
                                    ),
                                    reserved_tokens = GREATEST(0, reserved_tokens - :rtok)
                                WHERE id = :kid
                                """
                            ),
                            {
                                "rcost": int(row["reserved_micro_usd"]),
                                "rtok": int(row["reserved_tokens"]),
                                "kid": key_id,
                            },
                        )
                        conn.execute(
                            text(
                                "UPDATE usage_reservations SET status = 'EXPIRED' WHERE id = :rid"
                            ),
                            {"rid": str(row["id"])},
                        )
                return len(rows)

            total_expired += self._run_tx(_tx_key)
        return total_expired

    def prune_terminal_reservations(self, *, older_than_seconds: int = 86400) -> int:
        cutoff = datetime.now(UTC) - timedelta(seconds=older_than_seconds)
        with self._db.engine.begin() as conn:
            res = conn.execute(
                text(
                    "DELETE FROM usage_reservations "
                    "WHERE status IN ('SETTLED', 'RELEASED', 'EXPIRED', 'RECONCILED') "
                    "AND expires_at <= :cutoff"
                ),
                {"cutoff": cutoff},
            )
            return res.rowcount

    def get_user_tokens_used(self, key_id: UUID, user_id: str) -> int:
        with self._db.engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT COALESCE(SUM(total_tokens), 0) FROM usage_logs "
                    "WHERE virtual_key_id = :kid AND user_id = :uid"
                ),
                {"kid": str(key_id), "uid": user_id},
            ).fetchone()
            return int(row[0]) if row else 0

    def list_usage_logs(self, key_id: UUID) -> list[UsageLogRecord]:
        with self._db.engine.connect() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT * FROM usage_logs WHERE virtual_key_id = :kid "
                        "ORDER BY created_at DESC"
                    ),
                    {"kid": str(key_id)},
                )
                .mappings()
                .fetchall()
            )
        return [_row_to_usage_log(r) for r in rows]

    def list_usage_logs_filtered(
        self, *, tenant_id: str | None = None, limit: int = 500
    ) -> list[UsageLogRecord]:
        capped = max(1, min(limit, 2000))
        with self._db.engine.connect() as conn:
            if tenant_id is not None:
                rows = (
                    conn.execute(
                        text(
                            "SELECT * FROM usage_logs WHERE tenant_id = :tid "
                            "ORDER BY created_at DESC LIMIT :lim"
                        ),
                        {"tid": tenant_id, "lim": capped},
                    )
                    .mappings()
                    .fetchall()
                )
            else:
                rows = (
                    conn.execute(
                        text("SELECT * FROM usage_logs ORDER BY created_at DESC LIMIT :lim"),
                        {"lim": capped},
                    )
                    .mappings()
                    .fetchall()
                )
        return [_row_to_usage_log(r) for r in rows]

    def list_reservation_summaries(
        self, *, tenant_id: str | None = None, limit: int = 200
    ) -> list[dict[str, object]]:
        capped = max(1, min(limit, 1000))
        with self._db.engine.connect() as conn:
            if tenant_id is not None:
                rows = (
                    conn.execute(
                        text(
                            "SELECT r.id, r.request_id, r.virtual_key_id, r.user_id, "
                            "r.reserved_micro_usd, r.reserved_tokens, r.status, "
                            "r.created_at, r.expires_at, vk.tenant_id, "
                            "vk.project_id, vk.key_prefix "
                            "FROM usage_reservations r "
                            "JOIN virtual_keys vk ON vk.id = r.virtual_key_id "
                            "WHERE vk.tenant_id = :tid ORDER BY r.created_at DESC LIMIT :lim"
                        ),
                        {"tid": tenant_id, "lim": capped},
                    )
                    .mappings()
                    .fetchall()
                )
            else:
                rows = (
                    conn.execute(
                        text(
                            "SELECT r.id, r.request_id, r.virtual_key_id, r.user_id, "
                            "r.reserved_micro_usd, r.reserved_tokens, r.status, "
                            "r.created_at, r.expires_at, vk.tenant_id, "
                            "vk.project_id, vk.key_prefix "
                            "FROM usage_reservations r "
                            "JOIN virtual_keys vk ON vk.id = r.virtual_key_id "
                            "ORDER BY r.created_at DESC LIMIT :lim"
                        ),
                        {"lim": capped},
                    )
                    .mappings()
                    .fetchall()
                )
        return [dict(r) for r in rows]

    def create_revocation_request(self, record: RevocationRequestRecord) -> RevocationRequestRecord:
        with self._db.engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO revocation_requests (
                        id, virtual_key_id, requested_by, reason, status,
                        reviewed_by, review_notes, created_at, reviewed_at
                    ) VALUES (
                        :id, :kid, :rby, :reason, :status,
                        :rev_by, :notes, :created, :rev_at
                    )
                    """
                ),
                {
                    "id": str(record.id),
                    "kid": str(record.virtual_key_id),
                    "rby": record.requested_by,
                    "reason": record.reason,
                    "status": record.status,
                    "rev_by": record.reviewed_by,
                    "notes": record.review_notes,
                    "created": record.created_at,
                    "rev_at": record.reviewed_at,
                },
            )
        return record

    def get_revocation_request(
        self, request_id: UUID, *, tenant_id: str | None = None
    ) -> RevocationRequestRecord | None:
        with self._db.engine.connect() as conn:
            row = (
                conn.execute(
                    text(
                        """
                        SELECT r.* FROM revocation_requests r
                        JOIN virtual_keys k ON k.id = r.virtual_key_id
                        WHERE r.id = :id AND (CAST(:tid AS TEXT) IS NULL OR k.tenant_id = :tid)
                        """
                    ),
                    {"id": str(request_id), "tid": tenant_id},
                )
                .mappings()
                .fetchone()
            )
        return _row_to_revocation(row) if row else None

    def list_revocation_requests(
        self, status: str | None = None, *, tenant_id: str | None = None
    ) -> list[RevocationRequestRecord]:
        with self._db.engine.connect() as conn:
            rows = (
                conn.execute(
                    text(
                        """
                        SELECT r.* FROM revocation_requests r
                        JOIN virtual_keys k ON k.id = r.virtual_key_id
                        WHERE (CAST(:st AS TEXT) IS NULL OR r.status = :st)
                          AND (CAST(:tid AS TEXT) IS NULL OR k.tenant_id = :tid)
                        ORDER BY r.created_at DESC
                        """
                    ),
                    {"st": status, "tid": tenant_id},
                )
                .mappings()
                .fetchall()
            )
        return [_row_to_revocation(r) for r in rows]

    def update_revocation_request(
        self, record: RevocationRequestRecord, *, tenant_id: str | None = None
    ) -> bool:
        with self._db.engine.begin() as conn:
            res = conn.execute(
                text(
                    """
                    UPDATE revocation_requests r SET
                        status = :status,
                        reviewed_by = :rev_by,
                        review_notes = :notes,
                        reviewed_at = :rev_at
                    FROM virtual_keys k
                    WHERE r.virtual_key_id = k.id
                      AND r.id = :id
                      AND (CAST(:tid AS TEXT) IS NULL OR k.tenant_id = :tid)
                    """
                ),
                {
                    "status": record.status,
                    "rev_by": record.reviewed_by,
                    "notes": record.review_notes,
                    "rev_at": record.reviewed_at,
                    "id": str(record.id),
                    "tid": tenant_id,
                },
            )
            return res.rowcount > 0

    def commit_revocation_review(
        self,
        request: RevocationRequestRecord,
        key: VirtualKeyRecord,
        audit_event: AuditEventRecord,
        *,
        tenant_id: str | None = None,
    ) -> bool:
        def _tx(conn: Connection) -> bool:
            res = conn.execute(
                text(
                    """
                    UPDATE revocation_requests r SET
                        status = :status,
                        reviewed_by = :rev_by,
                        review_notes = :notes,
                        reviewed_at = :rev_at
                    FROM virtual_keys k
                    WHERE r.virtual_key_id = k.id
                      AND r.id = :id
                      AND r.status = 'pending'
                      AND (CAST(:tid AS TEXT) IS NULL OR k.tenant_id = :tid)
                    """
                ),
                {
                    "status": request.status,
                    "rev_by": request.reviewed_by,
                    "notes": request.review_notes,
                    "rev_at": request.reviewed_at,
                    "id": str(request.id),
                    "tid": tenant_id,
                },
            )
            if res.rowcount == 0:
                return False
            if request.status == "approved":
                conn.execute(
                    text(
                        "UPDATE virtual_keys SET is_active = :active, revoked_at = :rev, "
                        "updated_at = :upd WHERE id = :kid"
                    ),
                    {
                        "active": key.is_active,
                        "rev": key.revoked_at,
                        "upd": key.updated_at,
                        "kid": str(key.id),
                    },
                )
            conn.execute(
                text(
                    """
                    INSERT INTO audit_events (
                        id, tenant_id, actor_id, action, resource_type, resource_id,
                        before_state, after_state, request_id, created_at
                    ) VALUES (
                        :id, :tid, :actor, :action, :rtype, :rid,
                        CAST(:before AS jsonb), CAST(:after AS jsonb), :req_id, :created
                    )
                    """
                ),
                {
                    "id": str(audit_event.id),
                    "tid": audit_event.tenant_id,
                    "actor": audit_event.actor_id,
                    "action": audit_event.action,
                    "rtype": audit_event.resource_type,
                    "rid": audit_event.resource_id,
                    "before": json.dumps(audit_event.before_state)
                    if audit_event.before_state is not None
                    else None,
                    "after": json.dumps(audit_event.after_state)
                    if audit_event.after_state is not None
                    else None,
                    "req_id": audit_event.request_id,
                    "created": audit_event.created_at,
                },
            )
            return True

        return self._run_tx(_tx)

    def record_audit_event(self, event: AuditEventRecord) -> AuditEventRecord:
        with self._db.engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO audit_events (
                        id, tenant_id, actor_id, action, resource_type, resource_id,
                        before_state, after_state, request_id, created_at
                    ) VALUES (
                        :id, :tid, :actor, :action, :rtype, :rid,
                        CAST(:before AS jsonb), CAST(:after AS jsonb), :req_id, :created
                    )
                    """
                ),
                {
                    "id": str(event.id),
                    "tid": event.tenant_id,
                    "actor": event.actor_id,
                    "action": event.action,
                    "rtype": event.resource_type,
                    "rid": event.resource_id,
                    "before": json.dumps(event.before_state)
                    if event.before_state is not None
                    else None,
                    "after": json.dumps(event.after_state)
                    if event.after_state is not None
                    else None,
                    "req_id": event.request_id,
                    "created": event.created_at,
                },
            )
        return event

    def list_audit_events(self, tenant_id: str | None = None) -> list[AuditEventRecord]:
        with self._db.engine.connect() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT * FROM audit_events "
                        "WHERE (CAST(:tid AS TEXT) IS NULL OR tenant_id = :tid) "
                        "ORDER BY created_at DESC"
                    ),
                    {"tid": tenant_id},
                )
                .mappings()
                .fetchall()
            )
        return [_row_to_audit_event(r) for r in rows]

    def upsert_benchmark_result(self, record: ModelBenchmarkRecord) -> ModelBenchmarkRecord:
        record.validate()
        with self._db.engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO model_benchmark_results (
                        id, model_id, model_version, connection_id, task_type, complexity_level,
                        dataset_version, evaluation_version, quality_score, confidence_lower_bound,
                        sample_count, success_rate, schema_compliance_rate,
                        constraint_preservation_rate, input_tokens_avg, output_tokens_avg,
                        cost_micro_usd_avg, latency_p50_ms, latency_p95_ms, evaluated_at,
                        expires_at, status
                    ) VALUES (
                        :id, :mid, :mver, :cid, :ttype, :comp,
                        :dver, :ever, :q, :clb,
                        :sc, :sr, :scr, :cpr, :in_avg, :out_avg,
                        :cost_avg, :p50, :p95, :eval_at, :exp_at, :status
                    )
                    ON CONFLICT (
                        model_id, model_version, connection_id,
                        task_type, complexity_level, dataset_version
                    ) DO UPDATE SET
                        evaluation_version = EXCLUDED.evaluation_version,
                        quality_score = EXCLUDED.quality_score,
                        confidence_lower_bound = EXCLUDED.confidence_lower_bound,
                        sample_count = EXCLUDED.sample_count,
                        success_rate = EXCLUDED.success_rate,
                        schema_compliance_rate = EXCLUDED.schema_compliance_rate,
                        constraint_preservation_rate = EXCLUDED.constraint_preservation_rate,
                        input_tokens_avg = EXCLUDED.input_tokens_avg,
                        output_tokens_avg = EXCLUDED.output_tokens_avg,
                        cost_micro_usd_avg = EXCLUDED.cost_micro_usd_avg,
                        latency_p50_ms = EXCLUDED.latency_p50_ms,
                        latency_p95_ms = EXCLUDED.latency_p95_ms,
                        evaluated_at = EXCLUDED.evaluated_at,
                        expires_at = EXCLUDED.expires_at,
                        status = EXCLUDED.status
                    """
                ),
                {
                    "id": str(record.id),
                    "mid": record.model_id,
                    "mver": record.model_version,
                    "cid": record.connection_id,
                    "ttype": record.task_type,
                    "comp": record.complexity_level,
                    "dver": record.dataset_version,
                    "ever": record.evaluation_version,
                    "q": record.quality_score,
                    "clb": record.confidence_lower_bound,
                    "sc": record.sample_count,
                    "sr": record.success_rate,
                    "scr": record.schema_compliance_rate,
                    "cpr": record.constraint_preservation_rate,
                    "in_avg": record.input_tokens_avg,
                    "out_avg": record.output_tokens_avg,
                    "cost_avg": record.cost_micro_usd_avg,
                    "p50": record.latency_p50_ms,
                    "p95": record.latency_p95_ms,
                    "eval_at": record.evaluated_at,
                    "exp_at": record.expires_at,
                    "status": record.status,
                },
            )
        return record

    def list_benchmark_results(
        self, model_ids: list[str], task_type: str
    ) -> list[ModelBenchmarkRecord]:
        if not model_ids:
            return []
        with self._db.engine.connect() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT * FROM model_benchmark_results "
                        "WHERE model_id = ANY(:mids) AND task_type = :ttype"
                    ),
                    {"mids": model_ids, "ttype": task_type},
                )
                .mappings()
                .fetchall()
            )
        return [
            ModelBenchmarkRecord(
                id=UUID(str(r["id"])),
                model_id=str(r["model_id"]),
                model_version=str(r["model_version"]),
                connection_id=str(r["connection_id"]),
                task_type=str(r["task_type"]),
                complexity_level=str(r["complexity_level"]),
                dataset_version=str(r["dataset_version"]),
                evaluation_version=str(r["evaluation_version"]),
                quality_score=float(r["quality_score"]),
                confidence_lower_bound=float(r["confidence_lower_bound"]),
                sample_count=int(r["sample_count"]),
                success_rate=float(r["success_rate"]),
                schema_compliance_rate=float(r["schema_compliance_rate"]),
                constraint_preservation_rate=float(r["constraint_preservation_rate"]),
                input_tokens_avg=int(r["input_tokens_avg"]),
                output_tokens_avg=int(r["output_tokens_avg"]),
                cost_micro_usd_avg=int(r["cost_micro_usd_avg"]),
                latency_p50_ms=int(r["latency_p50_ms"]),
                latency_p95_ms=int(r["latency_p95_ms"]),
                evaluated_at=r["evaluated_at"],
                expires_at=r["expires_at"],
                status=str(r["status"]),
            )
            for r in rows
        ]

    def invalidate_model_benchmarks(
        self, model_id: str, *, model_version: str | None = None
    ) -> int:
        with self._db.engine.begin() as conn:
            res = conn.execute(
                text(
                    "UPDATE model_benchmark_results SET status = 'INVALIDATED' "
                    "WHERE model_id = :mid "
                    "AND (CAST(:mver AS TEXT) IS NULL OR model_version = :mver)"
                ),
                {"mid": model_id, "mver": model_version},
            )
            return res.rowcount

    @staticmethod
    def _row_to_policy_scope(row: RowMapping) -> PolicyScopeRecord:
        return PolicyScopeRecord(
            scope_type=str(row["scope_type"]),
            scope_id=str(row["scope_id"]),
            allowed_models=tuple(row["allowed_models"])
            if row["allowed_models"] is not None
            else None,
            allowed_providers=tuple(row["allowed_providers"])
            if row["allowed_providers"] is not None
            else None,
            allowed_routing_profiles=tuple(row["allowed_routing_profiles"])
            if row["allowed_routing_profiles"] is not None
            else None,
            max_input_tokens=row["max_input_tokens"],
            max_output_tokens=row["max_output_tokens"],
            max_cost_micro_usd=row["max_cost_micro_usd"],
            force_prompt_policy=row["force_prompt_policy"],
            allow_caching=bool(row["allow_caching"]),
            updated_at=row["updated_at"],
        )

    def get_policy_scope(self, scope_type: str, scope_id: str) -> PolicyScopeRecord | None:
        with self._db.engine.connect() as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT * FROM policy_scopes WHERE scope_type = :stype AND scope_id = :sid"
                    ),
                    {"stype": scope_type, "sid": scope_id},
                )
                .mappings()
                .fetchone()
            )
        if row is None:
            return None
        return self._row_to_policy_scope(row)

    def get_policy_scopes_batch(
        self, tenant_id: str, project_id: str
    ) -> tuple[PolicyScopeRecord | None, PolicyScopeRecord | None, PolicyScopeRecord | None]:
        """Fetch platform, tenant, and project policy scopes in a single round-trip."""
        with self._db.engine.connect() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT * FROM policy_scopes WHERE "
                        "(scope_type = 'platform' AND scope_id = 'platform') "
                        "OR (scope_type = 'tenant' AND scope_id = :tid) "
                        "OR (scope_type = 'project' AND scope_id = :pid)"
                    ),
                    {"tid": tenant_id, "pid": project_id},
                )
                .mappings()
                .fetchall()
            )
        by_type = {str(r["scope_type"]): self._row_to_policy_scope(r) for r in rows}
        return by_type.get("platform"), by_type.get("tenant"), by_type.get("project")

    def get_tenant_project_active(
        self, tenant_id: str, project_id: str
    ) -> tuple[bool | None, bool | None]:
        """Return (tenant_is_active, project_is_active) in one round-trip."""
        with self._db.engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT t.is_active AS t_active, p.is_active AS p_active "
                    "FROM tenants t "
                    "LEFT JOIN projects p ON p.id = :pid AND p.tenant_id = t.id "
                    "WHERE t.id = :tid"
                ),
                {"tid": tenant_id, "pid": project_id},
            ).fetchone()
        if row is None:
            return None, None
        t_active = bool(row[0]) if row[0] is not None else None
        p_active = bool(row[1]) if row[1] is not None else None
        return t_active, p_active

    def upsert_policy_scope(self, record: PolicyScopeRecord) -> PolicyScopeRecord:
        now = record.updated_at or datetime.now(UTC)
        with self._db.engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO policy_scopes (
                        scope_type, scope_id, allowed_models, allowed_providers,
                        allowed_routing_profiles, max_input_tokens, max_output_tokens,
                        max_cost_micro_usd, force_prompt_policy, allow_caching, updated_at
                    ) VALUES (
                        :stype, :sid, CAST(:amodels AS jsonb), CAST(:aprovs AS jsonb),
                        CAST(:aprofs AS jsonb), :min_tok, :mout_tok,
                        :mcost, :fpp, :acache, :uat
                    )
                    ON CONFLICT (scope_type, scope_id) DO UPDATE SET
                        allowed_models = EXCLUDED.allowed_models,
                        allowed_providers = EXCLUDED.allowed_providers,
                        allowed_routing_profiles = EXCLUDED.allowed_routing_profiles,
                        max_input_tokens = EXCLUDED.max_input_tokens,
                        max_output_tokens = EXCLUDED.max_output_tokens,
                        max_cost_micro_usd = EXCLUDED.max_cost_micro_usd,
                        force_prompt_policy = EXCLUDED.force_prompt_policy,
                        allow_caching = EXCLUDED.allow_caching,
                        updated_at = EXCLUDED.updated_at
                    """
                ),
                {
                    "stype": record.scope_type,
                    "sid": record.scope_id,
                    "amodels": json.dumps(list(record.allowed_models))
                    if record.allowed_models is not None
                    else None,
                    "aprovs": json.dumps(list(record.allowed_providers))
                    if record.allowed_providers is not None
                    else None,
                    "aprofs": json.dumps(list(record.allowed_routing_profiles))
                    if record.allowed_routing_profiles is not None
                    else None,
                    "min_tok": record.max_input_tokens,
                    "mout_tok": record.max_output_tokens,
                    "mcost": record.max_cost_micro_usd,
                    "fpp": record.force_prompt_policy,
                    "acache": record.allow_caching,
                    "uat": now,
                },
            )
        return record
