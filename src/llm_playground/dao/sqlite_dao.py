import json
import sqlite3
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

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
    budget_admits,
)
from llm_playground.db.database import Database, provider_uuid


def _row_to_tenant(row: sqlite3.Row) -> TenantRecord:
    return TenantRecord(
        id=row["id"],
        name=row["name"],
        is_active=bool(row["is_active"]),
        created_at=datetime.fromisoformat(row["created_at"]),
    )


def _row_to_project(row: sqlite3.Row) -> ProjectRecord:
    return ProjectRecord(
        id=row["id"],
        tenant_id=row["tenant_id"],
        name=row["name"],
        is_active=bool(row["is_active"]),
        created_at=datetime.fromisoformat(row["created_at"]),
    )


def _row_to_connection(row: sqlite3.Row) -> ConnectionRecord:
    return ConnectionRecord(
        id=UUID(row["id"]),
        tenant_id=row["tenant_id"],
        provider_code=row["provider_code"],
        connection_name=row["connection_name"],
        base_url=row["base_url"],
        encrypted_api_key=row["encrypted_api_key"],
        masked_api_key=row["masked_api_key"],
        additional_config=json.loads(row["additional_config"]),
        connection_status=row["connection_status"],
        connection_version=int(row["connection_version"]),
        last_verified_at=(
            datetime.fromisoformat(row["last_verified_at"]) if row["last_verified_at"] else None
        ),
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )


def _row_to_model(row: sqlite3.Row) -> ModelRecord:
    return ModelRecord(
        id=UUID(row["id"]),
        connection_id=UUID(row["connection_id"]),
        provider_code=row["provider_code"],
        model_id=row["model_id"],
        display_name=row["display_name"],
        model_type=row["model_type"],
        context_window=row["context_window"],
        capabilities=json.loads(row["capabilities"]),
        access_status=row["access_status"],
        is_enabled=bool(row["is_enabled"]),
        metadata=json.loads(row["metadata"]),
        last_test_latency_ms=row["last_test_latency_ms"],
        last_tested_at=(
            datetime.fromisoformat(row["last_tested_at"]) if row["last_tested_at"] else None
        ),
        last_synced_at=datetime.fromisoformat(row["last_synced_at"]),
    )


def _row_to_virtual_key(row: sqlite3.Row) -> VirtualKeyRecord:
    return VirtualKeyRecord(
        id=UUID(row["id"]),
        tenant_id=row["tenant_id"],
        project_id=row["project_id"],
        owner_user_id=row["owner_user_id"],
        name=row["name"],
        key_prefix=row["key_prefix"],
        key_hash=row["key_hash"],
        previous_key_hash=row["previous_key_hash"],
        previous_key_expires_at=(
            datetime.fromisoformat(row["previous_key_expires_at"])
            if row["previous_key_expires_at"]
            else None
        ),
        allowed_models=json.loads(row["allowed_models"]),
        allowed_providers=json.loads(row["allowed_providers"]),
        max_tokens_budget=row["max_tokens_budget"],
        tokens_used=row["tokens_used"],
        max_cost_micro_usd=row["max_cost_micro_usd"],
        cost_used_micro_usd=row["cost_used_micro_usd"],
        reserved_cost_micro_usd=row["reserved_cost_micro_usd"],
        reserved_tokens=row["reserved_tokens"],
        rpm_limit=row["rpm_limit"],
        tpm_limit=row["tpm_limit"],
        burst_capacity=row["burst_capacity"],
        max_concurrent_requests=row["max_concurrent_requests"],
        max_input_tokens=row["max_input_tokens"],
        max_output_tokens=row["max_output_tokens"],
        per_user_rpm_limit=row["per_user_rpm_limit"],
        per_user_token_budget=row["per_user_token_budget"],
        prompt_policy=row["prompt_policy"],
        is_active=bool(row["is_active"]),
        expires_at=datetime.fromisoformat(row["expires_at"]) if row["expires_at"] else None,
        revoked_at=datetime.fromisoformat(row["revoked_at"]) if row["revoked_at"] else None,
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )


def _row_to_usage_log(row: sqlite3.Row) -> UsageLogRecord:
    return UsageLogRecord(
        id=UUID(row["id"]),
        request_id=row["request_id"],
        tenant_id=row["tenant_id"],
        project_id=row["project_id"],
        virtual_key_id=UUID(row["virtual_key_id"]),
        user_id=row["user_id"],
        model=row["model"],
        provider_code=row["provider_code"],
        prompt_tokens=row["prompt_tokens"],
        completion_tokens=row["completion_tokens"],
        total_tokens=row["total_tokens"],
        reserved_cost_micro_usd=row["reserved_cost_micro_usd"],
        actual_cost_micro_usd=row["actual_cost_micro_usd"],
        price_version=row["price_version"],
        status=row["status"],
        created_at=datetime.fromisoformat(row["created_at"]),
    )


def _row_to_revocation_request(row: sqlite3.Row) -> RevocationRequestRecord:
    return RevocationRequestRecord(
        id=UUID(row["id"]),
        virtual_key_id=UUID(row["virtual_key_id"]),
        requested_by=row["requested_by"],
        reason=row["reason"],
        status=row["status"],
        reviewed_by=row["reviewed_by"],
        review_notes=row["review_notes"],
        created_at=datetime.fromisoformat(row["created_at"]),
        reviewed_at=datetime.fromisoformat(row["reviewed_at"]) if row["reviewed_at"] else None,
    )


def _row_to_audit_event(row: sqlite3.Row) -> AuditEventRecord:
    return AuditEventRecord(
        id=UUID(row["id"]),
        tenant_id=row["tenant_id"],
        actor_id=row["actor_id"],
        action=row["action"],
        resource_type=row["resource_type"],
        resource_id=row["resource_id"],
        before_state=json.loads(row["before_state"]) if row["before_state"] else None,
        after_state=json.loads(row["after_state"]) if row["after_state"] else None,
        request_id=row["request_id"],
        created_at=datetime.fromisoformat(row["created_at"]),
    )


class SqliteDAO:
    """SQLite Data Access Object with atomic micro-USD budget reservation and ledgers."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def create_tenant(self, record: TenantRecord) -> TenantRecord:
        with self._db.lock:
            self._db.conn.execute(
                "INSERT INTO tenants (id, name, is_active, created_at) VALUES (?, ?, ?, ?)",
                (record.id, record.name, int(record.is_active), record.created_at.isoformat()),
            )
            self._db.conn.commit()
        return record

    def get_tenant(self, tenant_id: str) -> TenantRecord | None:
        with self._db.lock:
            row = self._db.conn.execute(
                "SELECT * FROM tenants WHERE id = ?",
                (tenant_id,),
            ).fetchone()
            return _row_to_tenant(row) if row is not None else None

    def list_tenants(self, *, tenant_id: str | None = None) -> list[TenantRecord]:
        with self._db.lock:
            if tenant_id is None:
                rows = self._db.conn.execute(
                    "SELECT * FROM tenants ORDER BY created_at ASC"
                ).fetchall()
            else:
                rows = self._db.conn.execute(
                    "SELECT * FROM tenants WHERE id = ? ORDER BY created_at ASC", (tenant_id,)
                ).fetchall()
            return [_row_to_tenant(r) for r in rows]

    def create_project(self, record: ProjectRecord) -> ProjectRecord:
        with self._db.lock:
            self._db.conn.execute(
                """
                INSERT INTO projects (id, tenant_id, name, is_active, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    record.id,
                    record.tenant_id,
                    record.name,
                    int(record.is_active),
                    record.created_at.isoformat(),
                ),
            )
            self._db.conn.commit()
        return record

    def get_project(self, project_id: str, *, tenant_id: str | None = None) -> ProjectRecord | None:
        with self._db.lock:
            if tenant_id is None:
                row = self._db.conn.execute(
                    "SELECT * FROM projects WHERE id = ?",
                    (project_id,),
                ).fetchone()
            else:
                row = self._db.conn.execute(
                    "SELECT * FROM projects WHERE id = ? AND tenant_id = ?",
                    (project_id, tenant_id),
                ).fetchone()
            return _row_to_project(row) if row is not None else None

    def list_projects(self, tenant_id: str) -> list[ProjectRecord]:
        with self._db.lock:
            rows = self._db.conn.execute(
                "SELECT * FROM projects WHERE tenant_id = ? ORDER BY created_at ASC",
                (tenant_id,),
            ).fetchall()
            return [_row_to_project(r) for r in rows]

    def add_connection(self, record: ConnectionRecord) -> ConnectionRecord:
        with self._db.lock:
            self._db.conn.execute(
                """
                INSERT INTO llm_connections (
                    id, tenant_id, user_id, provider_id, provider_code, connection_name,
                    base_url, encrypted_api_key, masked_api_key, additional_config,
                    connection_status, connection_version, last_verified_at, created_at, updated_at
                ) VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(record.id),
                    record.tenant_id,
                    provider_uuid(record.provider_code),
                    record.provider_code,
                    record.connection_name,
                    record.base_url,
                    record.encrypted_api_key,
                    record.masked_api_key,
                    json.dumps(record.additional_config),
                    record.connection_status,
                    record.connection_version,
                    record.last_verified_at.isoformat() if record.last_verified_at else None,
                    record.created_at.isoformat(),
                    record.updated_at.isoformat(),
                ),
            )
            self._db.conn.commit()
        return record

    def update_connection(self, record: ConnectionRecord, *, tenant_id: str | None = None) -> bool:
        with self._db.lock:
            cursor = self._db.conn.execute(
                """
                UPDATE llm_connections SET
                    connection_name = ?,
                    base_url = ?,
                    encrypted_api_key = ?,
                    masked_api_key = ?,
                    additional_config = ?,
                    connection_status = ?,
                    connection_version = ?,
                    last_verified_at = ?,
                    updated_at = ?
                WHERE id = ? AND (? IS NULL OR tenant_id = ?)
                """,
                (
                    record.connection_name,
                    record.base_url,
                    record.encrypted_api_key,
                    record.masked_api_key,
                    json.dumps(record.additional_config),
                    record.connection_status,
                    record.connection_version,
                    record.last_verified_at.isoformat() if record.last_verified_at else None,
                    record.updated_at.isoformat(),
                    str(record.id),
                    tenant_id,
                    tenant_id,
                ),
            )
            self._db.conn.commit()
        return cursor.rowcount > 0

    def get_connection(
        self, connection_id: UUID, *, tenant_id: str | None = None
    ) -> ConnectionRecord | None:
        with self._db.lock:
            if tenant_id is None:
                row = self._db.conn.execute(
                    "SELECT * FROM llm_connections WHERE id = ?", (str(connection_id),)
                ).fetchone()
            else:
                row = self._db.conn.execute(
                    "SELECT * FROM llm_connections WHERE id = ? AND tenant_id = ?",
                    (str(connection_id), tenant_id),
                ).fetchone()
            return _row_to_connection(row) if row else None

    def list_connections(self, *, tenant_id: str | None = None) -> list[ConnectionRecord]:
        with self._db.lock:
            if tenant_id is None:
                rows = self._db.conn.execute(
                    "SELECT * FROM llm_connections ORDER BY created_at ASC"
                ).fetchall()
            else:
                rows = self._db.conn.execute(
                    "SELECT * FROM llm_connections WHERE tenant_id = ? ORDER BY created_at ASC",
                    (tenant_id,),
                ).fetchall()
            return [_row_to_connection(row) for row in rows]

    def delete_connection(self, connection_id: UUID, *, tenant_id: str | None = None) -> bool:
        with self._db.lock:
            if tenant_id is None:
                cursor = self._db.conn.execute(
                    "DELETE FROM llm_connections WHERE id = ?", (str(connection_id),)
                )
            else:
                cursor = self._db.conn.execute(
                    "DELETE FROM llm_connections WHERE id = ? AND tenant_id = ?",
                    (str(connection_id), tenant_id),
                )
            self._db.conn.commit()
            return cursor.rowcount > 0

    def upsert_models(
        self,
        connection: ConnectionRecord,
        discovered: list[DiscoveredModel],
    ) -> list[ModelRecord]:
        now_iso = datetime.now(UTC).isoformat()
        with self._db.lock:
            for item in discovered:
                metadata = {
                    **item.metadata,
                    **({"owned_by": item.owned_by} if item.owned_by else {}),
                }
                self._db.conn.execute(
                    """
                    INSERT INTO llm_models (
                        id, connection_id, provider_code, model_id, display_name,
                        model_type, context_window, capabilities, access_status,
                        is_enabled, metadata, last_synced_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'DISCOVERED', 1, ?, ?)
                    ON CONFLICT(connection_id, model_id) DO UPDATE SET
                        display_name = excluded.display_name,
                        model_type = excluded.model_type,
                        context_window = excluded.context_window,
                        capabilities = excluded.capabilities,
                        metadata = excluded.metadata,
                        last_synced_at = excluded.last_synced_at
                    """,
                    (
                        str(uuid4()),
                        str(connection.id),
                        connection.provider_code,
                        item.model_id,
                        item.display_name,
                        item.model_type,
                        item.context_window,
                        json.dumps(item.capabilities),
                        json.dumps(metadata),
                        now_iso,
                    ),
                )
            self._db.conn.commit()
        return self.list_models(connection.id)

    def update_model_access_status(
        self,
        connection_id: UUID,
        model_id: str,
        access_status: str,
        *,
        latency_ms: int | None = None,
        tenant_id: str | None = None,
    ) -> bool:
        now_iso = datetime.now(UTC).isoformat()
        with self._db.lock:
            cursor = self._db.conn.execute(
                """
                UPDATE llm_models
                SET access_status = ?, last_test_latency_ms = ?, last_tested_at = ?
                WHERE connection_id = ? AND model_id = ?
                  AND (? IS NULL OR EXISTS (
                      SELECT 1 FROM llm_connections c
                      WHERE c.id = llm_models.connection_id AND c.tenant_id = ?
                  ))
                """,
                (
                    access_status,
                    latency_ms,
                    now_iso,
                    str(connection_id),
                    model_id,
                    tenant_id,
                    tenant_id,
                ),
            )
            self._db.conn.commit()
            return cursor.rowcount > 0

    def invalidate_connection_models(
        self,
        connection_id: UUID,
        *,
        tenant_id: str | None = None,
    ) -> int:
        with self._db.lock:
            cursor = self._db.conn.execute(
                """
                UPDATE llm_models
                SET access_status = 'DISCOVERED', last_test_latency_ms = NULL, last_tested_at = NULL
                WHERE connection_id = ?
                  AND (? IS NULL OR EXISTS (
                      SELECT 1 FROM llm_connections c
                      WHERE c.id = llm_models.connection_id AND c.tenant_id = ?
                  ))
                """,
                (str(connection_id), tenant_id, tenant_id),
            )
            self._db.conn.execute(
                """
                UPDATE model_capability_verifications
                SET status = 'STALE'
                WHERE connection_id = ?
                  AND (? IS NULL OR EXISTS (
                      SELECT 1 FROM llm_connections c
                      WHERE c.id = model_capability_verifications.connection_id
                        AND c.tenant_id = ?
                  ))
                """,
                (str(connection_id), tenant_id, tenant_id),
            )
            self._db.conn.commit()
            return cursor.rowcount

    def upsert_capability_verification(
        self,
        record: CapabilityVerificationRecord,
    ) -> CapabilityVerificationRecord:
        with self._db.lock:
            self._db.conn.execute(
                """
                INSERT INTO model_capability_verifications (
                    id, connection_id, connection_version, model_id, capability,
                    status, verified_at, expires_at, probe_version, latency_ms, failure_code
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(connection_id, model_id, capability) DO UPDATE SET
                    connection_version = excluded.connection_version,
                    status = excluded.status,
                    verified_at = excluded.verified_at,
                    expires_at = excluded.expires_at,
                    probe_version = excluded.probe_version,
                    latency_ms = excluded.latency_ms,
                    failure_code = excluded.failure_code
                """,
                (
                    str(record.id),
                    str(record.connection_id),
                    record.connection_version,
                    record.model_id,
                    record.capability,
                    record.status,
                    record.verified_at.isoformat() if record.verified_at else None,
                    record.expires_at.isoformat() if record.expires_at else None,
                    record.probe_version,
                    record.latency_ms,
                    record.failure_code,
                ),
            )
            self._db.conn.commit()
            return record

    def get_capability_verification(
        self,
        connection_id: UUID,
        model_id: str,
        capability: str,
    ) -> CapabilityVerificationRecord | None:
        row = self._db.conn.execute(
            """
            SELECT * FROM model_capability_verifications
            WHERE connection_id = ? AND model_id = ? AND capability = ?
            """,
            (str(connection_id), model_id, capability),
        ).fetchone()
        if row is None:
            return None
        return CapabilityVerificationRecord(
            id=UUID(row["id"]),
            connection_id=UUID(row["connection_id"]),
            connection_version=int(row["connection_version"]),
            model_id=row["model_id"],
            capability=row["capability"],
            status=row["status"],
            verified_at=datetime.fromisoformat(row["verified_at"]) if row["verified_at"] else None,
            expires_at=datetime.fromisoformat(row["expires_at"]) if row["expires_at"] else None,
            probe_version=row["probe_version"],
            latency_ms=row["latency_ms"],
            failure_code=row["failure_code"],
        )

    def list_capability_verifications(
        self,
        connection_ids: list[UUID],
        capability: str,
    ) -> dict[tuple[UUID, str], CapabilityVerificationRecord]:
        if not connection_ids:
            return {}
        placeholders = ",".join("?" for _ in connection_ids)
        rows = self._db.conn.execute(
            f"""
            SELECT * FROM model_capability_verifications
            WHERE capability = ? AND connection_id IN ({placeholders})
            """,
            (capability, *(str(cid) for cid in connection_ids)),
        ).fetchall()
        result: dict[tuple[UUID, str], CapabilityVerificationRecord] = {}
        for row in rows:
            rec = CapabilityVerificationRecord(
                id=UUID(row["id"]),
                connection_id=UUID(row["connection_id"]),
                connection_version=int(row["connection_version"]),
                model_id=row["model_id"],
                capability=row["capability"],
                status=row["status"],
                verified_at=(
                    datetime.fromisoformat(row["verified_at"]) if row["verified_at"] else None
                ),
                expires_at=(
                    datetime.fromisoformat(row["expires_at"]) if row["expires_at"] else None
                ),
                probe_version=row["probe_version"],
                latency_ms=row["latency_ms"],
                failure_code=row["failure_code"],
            )
            result[(rec.connection_id, rec.model_id)] = rec
        return result

    def list_models(
        self,
        connection_id: UUID | None = None,
        *,
        tenant_id: str | None = None,
    ) -> list[ModelRecord]:
        with self._db.lock:
            if connection_id is not None and tenant_id is not None:
                rows = self._db.conn.execute(
                    """SELECT m.* FROM llm_models m
                    JOIN llm_connections c ON m.connection_id = c.id
                    WHERE m.connection_id = ? AND c.tenant_id = ?
                    ORDER BY m.model_id ASC""",
                    (str(connection_id), tenant_id),
                ).fetchall()
            elif connection_id is not None:
                rows = self._db.conn.execute(
                    "SELECT * FROM llm_models WHERE connection_id = ? ORDER BY model_id ASC",
                    (str(connection_id),),
                ).fetchall()
            elif tenant_id is not None:
                rows = self._db.conn.execute(
                    """
                    SELECT m.* FROM llm_models m
                    JOIN llm_connections c ON m.connection_id = c.id
                    WHERE c.tenant_id = ?
                    ORDER BY m.model_id ASC
                    """,
                    (tenant_id,),
                ).fetchall()
            else:
                rows = self._db.conn.execute(
                    "SELECT * FROM llm_models ORDER BY model_id ASC"
                ).fetchall()
            return [_row_to_model(row) for row in rows]

    def get_model(self, connection_id: UUID, model_id: str) -> ModelRecord | None:
        with self._db.lock:
            row = self._db.conn.execute(
                "SELECT * FROM llm_models WHERE connection_id = ? AND model_id = ?",
                (str(connection_id), model_id),
            ).fetchone()
            return _row_to_model(row) if row else None

    def find_connection_for_model(
        self,
        model_id: str,
        *,
        tenant_id: str | None = None,
        allowed_providers: list[str] | None = None,
    ) -> ConnectionRecord | None:
        with self._db.lock:
            if tenant_id is not None:
                rows = self._db.conn.execute(
                    """
                    SELECT c.* FROM llm_connections c
                    JOIN llm_models m ON m.connection_id = c.id
                    WHERE m.model_id = ? AND m.is_enabled = 1 AND c.tenant_id = ?
                    ORDER BY CASE WHEN m.access_status = 'VERIFIED' THEN 0 ELSE 1 END
                    """,
                    (model_id, tenant_id),
                ).fetchall()
            else:
                rows = self._db.conn.execute(
                    """
                    SELECT c.* FROM llm_connections c
                    JOIN llm_models m ON m.connection_id = c.id
                    WHERE m.model_id = ? AND m.is_enabled = 1
                    ORDER BY CASE WHEN m.access_status = 'VERIFIED' THEN 0 ELSE 1 END
                    """,
                    (model_id,),
                ).fetchall()
            for row in rows:
                if not allowed_providers or row["provider_code"] in allowed_providers:
                    return _row_to_connection(row)
            return None

    def create_virtual_key(self, record: VirtualKeyRecord) -> VirtualKeyRecord:
        with self._db.lock:
            self._db.conn.execute(
                """
                INSERT INTO virtual_keys (
                    id, tenant_id, project_id, owner_user_id, name, key_prefix, key_hash,
                    previous_key_hash, previous_key_expires_at, allowed_models, allowed_providers,
                    max_tokens_budget, tokens_used, max_cost_micro_usd, cost_used_micro_usd,
                    reserved_cost_micro_usd, rpm_limit, tpm_limit, burst_capacity,
                    max_concurrent_requests, max_input_tokens, max_output_tokens,
                    per_user_rpm_limit, per_user_token_budget, prompt_policy, is_active,
                    expires_at, revoked_at, created_at, updated_at
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?
                )
                """,
                (
                    str(record.id),
                    record.tenant_id,
                    record.project_id,
                    record.owner_user_id,
                    record.name,
                    record.key_prefix,
                    record.key_hash,
                    record.previous_key_hash,
                    (
                        record.previous_key_expires_at.isoformat()
                        if record.previous_key_expires_at
                        else None
                    ),
                    json.dumps(record.allowed_models),
                    json.dumps(record.allowed_providers),
                    record.max_tokens_budget,
                    record.tokens_used,
                    record.max_cost_micro_usd,
                    record.cost_used_micro_usd,
                    record.reserved_cost_micro_usd,
                    record.rpm_limit,
                    record.tpm_limit,
                    record.burst_capacity,
                    record.max_concurrent_requests,
                    record.max_input_tokens,
                    record.max_output_tokens,
                    record.per_user_rpm_limit,
                    record.per_user_token_budget,
                    record.prompt_policy,
                    int(record.is_active),
                    record.expires_at.isoformat() if record.expires_at else None,
                    record.revoked_at.isoformat() if record.revoked_at else None,
                    record.created_at.isoformat(),
                    record.updated_at.isoformat(),
                ),
            )
            self._db.conn.commit()
        return record

    def get_virtual_key(
        self, key_id: UUID, *, tenant_id: str | None = None
    ) -> VirtualKeyRecord | None:
        with self._db.lock:
            if tenant_id is None:
                row = self._db.conn.execute(
                    "SELECT * FROM virtual_keys WHERE id = ?", (str(key_id),)
                ).fetchone()
            else:
                row = self._db.conn.execute(
                    "SELECT * FROM virtual_keys WHERE id = ? AND tenant_id = ?",
                    (str(key_id), tenant_id),
                ).fetchone()
            return _row_to_virtual_key(row) if row else None

    def get_virtual_key_by_hash(self, key_hash: str) -> VirtualKeyRecord | None:
        now_iso = datetime.now(UTC).isoformat()
        with self._db.lock:
            row = self._db.conn.execute(
                """
                SELECT * FROM virtual_keys
                WHERE key_hash = ?
                   OR (
                       previous_key_hash = ?
                       AND previous_key_expires_at IS NOT NULL
                       AND previous_key_expires_at > ?
                   )
                """,
                (key_hash, key_hash, now_iso),
            ).fetchone()
            return _row_to_virtual_key(row) if row else None

    def list_virtual_keys(self, *, tenant_id: str | None = None) -> list[VirtualKeyRecord]:
        with self._db.lock:
            if tenant_id is None:
                rows = self._db.conn.execute(
                    "SELECT * FROM virtual_keys ORDER BY created_at ASC"
                ).fetchall()
            else:
                rows = self._db.conn.execute(
                    "SELECT * FROM virtual_keys WHERE tenant_id = ? ORDER BY created_at ASC",
                    (tenant_id,),
                ).fetchall()
            return [_row_to_virtual_key(row) for row in rows]

    def update_virtual_key(self, record: VirtualKeyRecord, *, tenant_id: str | None = None) -> bool:
        with self._db.lock:
            cursor = self._db.conn.execute(
                """
                UPDATE virtual_keys SET
                    name = ?,
                    key_prefix = ?,
                    key_hash = ?,
                    previous_key_hash = ?,
                    previous_key_expires_at = ?,
                    allowed_models = ?,
                    allowed_providers = ?,
                    max_tokens_budget = ?,
                    tokens_used = ?,
                    max_cost_micro_usd = ?,
                    cost_used_micro_usd = ?,
                    reserved_cost_micro_usd = ?,
                    rpm_limit = ?,
                    burst_capacity = ?,
                    per_user_rpm_limit = ?,
                    per_user_token_budget = ?,
                    prompt_policy = ?,
                    is_active = ?,
                    expires_at = ?,
                    revoked_at = ?,
                    updated_at = ?
                WHERE id = ? AND (? IS NULL OR tenant_id = ?)
                """,
                (
                    record.name,
                    record.key_prefix,
                    record.key_hash,
                    record.previous_key_hash,
                    (
                        record.previous_key_expires_at.isoformat()
                        if record.previous_key_expires_at
                        else None
                    ),
                    json.dumps(record.allowed_models),
                    json.dumps(record.allowed_providers),
                    record.max_tokens_budget,
                    record.tokens_used,
                    record.max_cost_micro_usd,
                    record.cost_used_micro_usd,
                    record.reserved_cost_micro_usd,
                    record.rpm_limit,
                    record.burst_capacity,
                    record.per_user_rpm_limit,
                    record.per_user_token_budget,
                    record.prompt_policy,
                    int(record.is_active),
                    record.expires_at.isoformat() if record.expires_at else None,
                    record.revoked_at.isoformat() if record.revoked_at else None,
                    record.updated_at.isoformat(),
                    str(record.id),
                    tenant_id,
                    tenant_id,
                ),
            )
            self._db.conn.commit()
        return cursor.rowcount > 0

    def reserve_budget(
        self,
        key_id: UUID,
        amount_micro_usd: int,
        *,
        reserve_tokens: int = 0,
        user_id: str = "anonymous",
        reservation_id: UUID | None = None,
        request_id: str = "",
        ttl_seconds: int = 300,
    ) -> UUID | None:
        """Atomically reserve budget under the soft-budget rule (see `budget_admits`).

        The estimate may exceed what is left; the request still runs to completion and
        settles its real usage. In the last 10% only one request may be in flight, so
        overrun is bounded by a single request. Check and update share one IMMEDIATE
        transaction under the DB lock, so "first to reserve wins" is race-free.
        """
        res_id = reservation_id or uuid4()
        req_id = request_id or f"res_{res_id}"
        now = datetime.now(UTC)
        expires = now + timedelta(seconds=ttl_seconds)
        with self._db.lock:
            self._db.conn.execute("BEGIN IMMEDIATE")
            try:
                key = self._db.conn.execute(
                    "SELECT * FROM virtual_keys WHERE id = ? AND is_active = 1 "
                    "AND revoked_at IS NULL",
                    (str(key_id),),
                ).fetchone()
                admitted = (
                    key is not None
                    and budget_admits(
                        key["max_cost_micro_usd"],
                        key["cost_used_micro_usd"],
                        key["reserved_cost_micro_usd"],
                    )
                    and budget_admits(
                        key["max_tokens_budget"], key["tokens_used"], key["reserved_tokens"]
                    )
                )
                if admitted and key["per_user_token_budget"] is not None:
                    pending_row = self._db.conn.execute(
                        "SELECT COALESCE(SUM(reserved_tokens), 0) AS r FROM usage_reservations "
                        "WHERE virtual_key_id = ? AND user_id = ? "
                        "AND status IN ('PENDING', 'IN_FLIGHT', 'UNCERTAIN')",
                        (str(key_id), user_id),
                    ).fetchone()
                    admitted = budget_admits(
                        key["per_user_token_budget"],
                        self._user_tokens_since_reset(key_id, user_id),
                        int(pending_row["r"]),
                    )
                if not admitted:
                    self._db.conn.rollback()
                    return None

                self._db.conn.execute(
                    """
                    UPDATE virtual_keys
                    SET reserved_cost_micro_usd = reserved_cost_micro_usd + ?,
                        reserved_tokens = reserved_tokens + ?
                    WHERE id = ?
                    """,
                    (amount_micro_usd, reserve_tokens, str(key_id)),
                )
                self._db.conn.execute(
                    """
                    INSERT INTO usage_reservations (
                        id, request_id, virtual_key_id, user_id, reserved_micro_usd,
                        reserved_tokens, status, created_at, expires_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'PENDING', ?, ?)
                    """,
                    (
                        str(res_id),
                        req_id,
                        str(key_id),
                        user_id,
                        amount_micro_usd,
                        reserve_tokens,
                        now.isoformat(),
                        expires.isoformat(),
                    ),
                )
                self._db.conn.commit()
                return res_id
            except Exception:
                self._db.conn.rollback()
                raise

    def settle_usage(
        self,
        log: UsageLogRecord,
        *,
        reservation_id: UUID | None = None,
    ) -> None:
        with self._db.lock:
            self._db.conn.execute("BEGIN IMMEDIATE")
            try:
                claimed, res_cost, res_tokens = self._claim_reservation_with_amounts(
                    reservation_id,
                    "SETTLED",
                    key_id=log.virtual_key_id,
                    allow_late=True,
                )
                if not claimed:
                    self._db.conn.commit()
                    return
                request_id = log.request_id
                user_id = log.user_id
                if reservation_id is not None:
                    reservation = self._db.conn.execute(
                        "SELECT request_id, user_id FROM usage_reservations WHERE id = ?",
                        (str(reservation_id),),
                    ).fetchone()
                    if reservation is None:
                        raise ValueError("Budget reservation does not exist.")
                    request_id = reservation["request_id"]
                    user_id = reservation["user_id"]
                self._db.conn.execute(
                    """
                    INSERT INTO usage_logs (
                        id, request_id, tenant_id, project_id, virtual_key_id, user_id,
                        model, provider_code, prompt_tokens, completion_tokens, total_tokens,
                        reserved_cost_micro_usd, actual_cost_micro_usd, price_version,
                        status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(log.id),
                        request_id,
                        log.tenant_id,
                        log.project_id,
                        str(log.virtual_key_id),
                        user_id,
                        log.model,
                        log.provider_code,
                        log.prompt_tokens,
                        log.completion_tokens,
                        log.total_tokens,
                        log.reserved_cost_micro_usd,
                        log.actual_cost_micro_usd,
                        log.price_version,
                        log.status,
                        log.created_at.isoformat(),
                    ),
                )
                give_back_cost = (
                    (res_cost if res_cost is not None else log.reserved_cost_micro_usd)
                    if claimed
                    else 0
                )
                give_back_tokens = (
                    (res_tokens if res_tokens is not None else log.reserved_tokens)
                    if claimed
                    else 0
                )
                self._db.conn.execute(
                    """
                    UPDATE virtual_keys SET
                        reserved_cost_micro_usd = MAX(0, reserved_cost_micro_usd - ?),
                        reserved_tokens = MAX(0, reserved_tokens - ?),
                        tokens_used = tokens_used + ?,
                        cost_used_micro_usd = cost_used_micro_usd + ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        give_back_cost,
                        give_back_tokens,
                        log.total_tokens,
                        log.actual_cost_micro_usd,
                        log.created_at.isoformat(),
                        str(log.virtual_key_id),
                    ),
                )
                self._db.conn.commit()
            except Exception:
                self._db.conn.rollback()
                raise

    def release_reservation(
        self,
        key_id: UUID,
        amount_micro_usd: int,
        *,
        reserve_tokens: int = 0,
        reservation_id: UUID | None = None,
    ) -> None:
        with self._db.lock:
            claimed, res_cost, res_tokens = self._claim_reservation_with_amounts(
                reservation_id, "RELEASED", key_id=key_id
            )
            if claimed:
                self._db.conn.execute(
                    """
                    UPDATE virtual_keys
                    SET reserved_cost_micro_usd = MAX(0, reserved_cost_micro_usd - ?),
                        reserved_tokens = MAX(0, reserved_tokens - ?)
                    WHERE id = ?
                    """,
                    (
                        res_cost if res_cost is not None else amount_micro_usd,
                        res_tokens if res_tokens is not None else reserve_tokens,
                        str(key_id),
                    ),
                )
            self._db.conn.commit()

    def _claim_reservation_with_amounts(
        self,
        reservation_id: UUID | None,
        new_status: str,
        *,
        key_id: UUID | None = None,
        request_id: str | None = None,
        user_id: str | None = None,
        allow_late: bool = False,
    ) -> tuple[bool, int | None, int | None]:
        """Move a PENDING/IN_FLIGHT reservation to new_status and return its reserved amounts."""
        if reservation_id is None:
            return True, None, None
        allowed_statuses = (
            "status IN ('PENDING', 'IN_FLIGHT', 'EXPIRED')"
            if allow_late
            else "status IN ('PENDING', 'IN_FLIGHT')"
        )
        clauses = ["id = ?", allowed_statuses]
        params = [str(reservation_id)]
        if key_id is not None:
            clauses.append("virtual_key_id = ?")
            params.append(str(key_id))
        if request_id is not None:
            clauses.append("request_id = ?")
            params.append(request_id)
        if user_id is not None:
            clauses.append("user_id = ?")
            params.append(user_id)
        where = " AND ".join(clauses)
        row = self._db.conn.execute(
            f"SELECT status, reserved_micro_usd, reserved_tokens "
            f"FROM usage_reservations WHERE {where}",
            params,
        ).fetchone()
        if row is None:
            return False, None, None
        late = row["status"] == "EXPIRED"
        cursor = self._db.conn.execute(
            f"UPDATE usage_reservations SET status = ? WHERE {where}",
            ["SETTLED_LATE" if late else new_status, *params],
        )
        if cursor.rowcount == 0:
            return False, None, None
        return (
            True,
            0 if late else int(row["reserved_micro_usd"]),
            0 if late else int(row["reserved_tokens"]),
        )

    def reset_usage(self, key_id: UUID, *, tenant_id: str | None = None) -> bool:
        now = datetime.now(UTC).isoformat()
        tenant_clause, params = (
            ("", ()) if tenant_id is None else (" AND tenant_id = ?", (tenant_id,))
        )
        with self._db.lock:
            cursor = self._db.conn.execute(
                "UPDATE virtual_keys SET tokens_used = 0, cost_used_micro_usd = 0, "
                "usage_reset_at = ?, updated_at = ? WHERE id = ?" + tenant_clause,
                (now, now, str(key_id), *params),
            )
            self._db.conn.commit()
            return cursor.rowcount > 0

    def _user_tokens_since_reset(self, key_id: UUID, user_id: str) -> int:
        row = self._db.conn.execute(
            """
            SELECT COALESCE(SUM(total_tokens), 0) AS total FROM usage_logs
            WHERE virtual_key_id = ? AND user_id = ?
              AND created_at > COALESCE(
                  (SELECT usage_reset_at FROM virtual_keys WHERE id = ?), ''
              )
            """,
            (str(key_id), user_id, str(key_id)),
        ).fetchone()
        return int(row["total"]) if row else 0

    def mark_reservation_in_flight(self, reservation_id: UUID) -> bool:
        """Atomically transition PENDING -> IN_FLIGHT only if unexpired (CAS)."""
        now_iso = datetime.now(UTC).isoformat()
        with self._db.lock:
            cursor = self._db.conn.execute(
                """
                UPDATE usage_reservations
                SET status = 'IN_FLIGHT'
                WHERE id = ? AND status = 'PENDING' AND expires_at > ?
                """,
                (str(reservation_id), now_iso),
            )
            self._db.conn.commit()
            return cursor.rowcount > 0

    def mark_reservation_uncertain(self, reservation_id: UUID) -> bool:
        """Transition a PENDING/IN_FLIGHT reservation to UNCERTAIN on upstream timeout."""
        with self._db.lock:
            cursor = self._db.conn.execute(
                """
                UPDATE usage_reservations
                SET status = 'UNCERTAIN'
                WHERE id = ? AND status IN ('PENDING', 'IN_FLIGHT')
                """,
                (str(reservation_id),),
            )
            self._db.conn.commit()
            return cursor.rowcount > 0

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
        """Append one verified adjustment and update counters in the same transaction."""
        if actual_tokens < 0 or actual_cost_micro_usd < 0 or not model or not provider_code:
            raise ValueError("Verified usage and provider identity are required.")
        now = datetime.now(UTC).isoformat()
        with self._db.lock:
            self._db.conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._db.conn.execute(
                    """
                    SELECT r.*, k.tenant_id, k.project_id, k.tokens_used,
                           k.cost_used_micro_usd, k.usage_reset_at
                    FROM usage_reservations r
                    JOIN virtual_keys k ON k.id = r.virtual_key_id
                    WHERE r.id = ?
                    """,
                    (str(reservation_id),),
                ).fetchone()
                if row is None or row["status"] != "SETTLED_UNCERTAIN":
                    self._db.conn.rollback()
                    return False
                original = self._db.conn.execute(
                    "SELECT created_at FROM usage_logs WHERE request_id = ? "
                    "AND status = 'settled_uncertain'",
                    (row["request_id"],),
                ).fetchone()
                if original is None:
                    raise ValueError("Conservative settlement evidence is missing.")
                token_delta = actual_tokens - int(row["reserved_tokens"])
                cost_delta = actual_cost_micro_usd - int(row["reserved_micro_usd"])
                current_epoch = row["usage_reset_at"] is None or datetime.fromisoformat(
                    original["created_at"]
                ) > datetime.fromisoformat(row["usage_reset_at"])
                if current_epoch and (
                    int(row["tokens_used"]) + token_delta < 0
                    or int(row["cost_used_micro_usd"]) + cost_delta < 0
                ):
                    raise ValueError("Reconciliation would underflow authoritative counters.")
                self._db.conn.execute(
                    """
                    INSERT INTO usage_logs (
                        id, request_id, tenant_id, project_id, virtual_key_id, user_id,
                        model, provider_code, prompt_tokens, completion_tokens,
                        total_tokens, reserved_cost_micro_usd, actual_cost_micro_usd,
                        price_version, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, 0, ?,
                              'verified_reconciliation', 'late_adjustment', ?)
                    """,
                    (
                        str(reconciliation_id),
                        row["request_id"],
                        row["tenant_id"],
                        row["project_id"],
                        row["virtual_key_id"],
                        row["user_id"],
                        model,
                        provider_code,
                        token_delta,
                        token_delta,
                        cost_delta,
                        now,
                    ),
                )
                if current_epoch:
                    self._db.conn.execute(
                        "UPDATE virtual_keys SET tokens_used = tokens_used + ?, "
                        "cost_used_micro_usd = cost_used_micro_usd + ? WHERE id = ?",
                        (token_delta, cost_delta, row["virtual_key_id"]),
                    )
                self._db.conn.execute(
                    "UPDATE usage_reservations SET status = 'RECONCILED' "
                    "WHERE id = ? AND status = 'SETTLED_UNCERTAIN'",
                    (str(reservation_id),),
                )
                self._db.conn.commit()
                return True
            except Exception:
                self._db.conn.rollback()
                raise

    def expire_stale_reservations(self) -> int:
        now_iso = datetime.now(UTC).isoformat()
        with self._db.lock:
            rows = self._db.conn.execute(
                """
                SELECT r.id, r.request_id, r.virtual_key_id, r.user_id,
                       r.reserved_micro_usd, r.reserved_tokens, r.status,
                       k.tenant_id, k.project_id, k.max_cost_micro_usd,
                       k.max_tokens_budget, k.per_user_token_budget
                FROM usage_reservations r
                JOIN virtual_keys k ON k.id = r.virtual_key_id
                WHERE r.status IN ('PENDING', 'IN_FLIGHT', 'UNCERTAIN') AND r.expires_at <= ?
                """,
                (now_iso,),
            ).fetchall()
            for row in rows:
                if row["status"] in ("IN_FLIGHT", "UNCERTAIN"):
                    # Every dispatched attempt retains conservative billing evidence.
                    self._db.conn.execute(
                        """
                        UPDATE virtual_keys
                        SET cost_used_micro_usd = cost_used_micro_usd + ?,
                            tokens_used = tokens_used + ?,
                            reserved_cost_micro_usd = MAX(0, reserved_cost_micro_usd - ?),
                            reserved_tokens = MAX(0, reserved_tokens - ?)
                        WHERE id = ?
                        """,
                        (
                            row["reserved_micro_usd"],
                            row["reserved_tokens"],
                            row["reserved_micro_usd"],
                            row["reserved_tokens"],
                            row["virtual_key_id"],
                        ),
                    )
                    self._db.conn.execute(
                        """
                            INSERT INTO usage_logs (
                                id, request_id, tenant_id, project_id, virtual_key_id, user_id,
                                model, provider_code, prompt_tokens, completion_tokens,
                                total_tokens, reserved_cost_micro_usd, actual_cost_micro_usd,
                                price_version, status, created_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                        (
                            str(uuid4()),
                            row["request_id"],
                            row["tenant_id"],
                            row["project_id"],
                            row["virtual_key_id"],
                            row["user_id"],
                            "unknown",
                            "",
                            row["reserved_tokens"],
                            0,
                            row["reserved_tokens"],
                            row["reserved_micro_usd"],
                            row["reserved_micro_usd"],
                            "reconciled",
                            "settled_uncertain",
                            now_iso,
                        ),
                    )
                    self._db.conn.execute(
                        "UPDATE usage_reservations SET status = 'SETTLED_UNCERTAIN' WHERE id = ?",
                        (row["id"],),
                    )
                else:
                    self._db.conn.execute(
                        """
                        UPDATE virtual_keys
                        SET reserved_cost_micro_usd = MAX(0, reserved_cost_micro_usd - ?),
                            reserved_tokens = MAX(0, reserved_tokens - ?)
                        WHERE id = ?
                        """,
                        (row["reserved_micro_usd"], row["reserved_tokens"], row["virtual_key_id"]),
                    )
                    self._db.conn.execute(
                        "UPDATE usage_reservations SET status = 'EXPIRED' WHERE id = ?",
                        (row["id"],),
                    )
            self._db.conn.commit()
            return len(rows)

    def prune_terminal_reservations(self, *, older_than_seconds: int = 86400) -> int:
        """Delete settled/released/expired reservation rows to bound table growth.

        Only terminal rows are removed; PENDING reservations (budget still held) are kept.
        The ledger (usage_logs) and audit trail are untouched — those are retained records.
        """
        cutoff = (datetime.now(UTC) - timedelta(seconds=older_than_seconds)).isoformat()
        with self._db.lock:
            cursor = self._db.conn.execute(
                """
                DELETE FROM usage_reservations
                WHERE status IN (
                    'SETTLED', 'SETTLED_LATE', 'RECONCILED', 'RELEASED', 'EXPIRED'
                )
                  AND created_at <= ?
                """,
                (cutoff,),
            )
            self._db.conn.commit()
            return cursor.rowcount

    def get_user_tokens_used(self, key_id: UUID, user_id: str) -> int:
        with self._db.lock:
            return self._user_tokens_since_reset(key_id, user_id)

    def list_usage_logs(self, key_id: UUID) -> list[UsageLogRecord]:
        with self._db.lock:
            rows = self._db.conn.execute(
                "SELECT * FROM usage_logs WHERE virtual_key_id = ? ORDER BY created_at DESC",
                (str(key_id),),
            ).fetchall()
            return [_row_to_usage_log(row) for row in rows]

    def list_usage_logs_filtered(
        self, *, tenant_id: str | None = None, limit: int = 500
    ) -> list[UsageLogRecord]:
        capped = max(1, min(limit, 2000))
        with self._db.lock:
            if tenant_id is not None:
                rows = self._db.conn.execute(
                    "SELECT * FROM usage_logs WHERE tenant_id = ? ORDER BY created_at DESC LIMIT ?",
                    (tenant_id, capped),
                ).fetchall()
            else:
                rows = self._db.conn.execute(
                    "SELECT * FROM usage_logs ORDER BY created_at DESC LIMIT ?",
                    (capped,),
                ).fetchall()
            return [_row_to_usage_log(row) for row in rows]

    def list_reservation_summaries(
        self, *, tenant_id: str | None = None, limit: int = 200
    ) -> list[dict[str, object]]:
        capped = max(1, min(limit, 1000))
        with self._db.lock:
            if tenant_id is not None:
                rows = self._db.conn.execute(
                    """
                    SELECT r.id, r.request_id, r.virtual_key_id, r.user_id,
                           r.reserved_micro_usd, r.reserved_tokens, r.status,
                           r.created_at, r.expires_at, vk.tenant_id, vk.project_id, vk.key_prefix
                    FROM usage_reservations r
                    JOIN virtual_keys vk ON vk.id = r.virtual_key_id
                    WHERE vk.tenant_id = ?
                    ORDER BY r.created_at DESC LIMIT ?
                    """,
                    (tenant_id, capped),
                ).fetchall()
            else:
                rows = self._db.conn.execute(
                    """
                    SELECT r.id, r.request_id, r.virtual_key_id, r.user_id,
                           r.reserved_micro_usd, r.reserved_tokens, r.status,
                           r.created_at, r.expires_at, vk.tenant_id, vk.project_id, vk.key_prefix
                    FROM usage_reservations r
                    JOIN virtual_keys vk ON vk.id = r.virtual_key_id
                    ORDER BY r.created_at DESC LIMIT ?
                    """,
                    (capped,),
                ).fetchall()
            return [dict(row) for row in rows]

    def create_revocation_request(self, record: RevocationRequestRecord) -> RevocationRequestRecord:
        with self._db.lock:
            self._db.conn.execute(
                """
                INSERT INTO revocation_requests (
                    id, virtual_key_id, requested_by, reason, status,
                    reviewed_by, review_notes, created_at, reviewed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(record.id),
                    str(record.virtual_key_id),
                    record.requested_by,
                    record.reason,
                    record.status,
                    record.reviewed_by,
                    record.review_notes,
                    record.created_at.isoformat(),
                    record.reviewed_at.isoformat() if record.reviewed_at else None,
                ),
            )
            self._db.conn.commit()
        return record

    def get_revocation_request(
        self, request_id: UUID, *, tenant_id: str | None = None
    ) -> RevocationRequestRecord | None:
        with self._db.lock:
            if tenant_id is None:
                row = self._db.conn.execute(
                    "SELECT * FROM revocation_requests WHERE id = ?", (str(request_id),)
                ).fetchone()
            else:
                row = self._db.conn.execute(
                    """SELECT r.* FROM revocation_requests r
                    JOIN virtual_keys k ON k.id = r.virtual_key_id
                    WHERE r.id = ? AND k.tenant_id = ?""",
                    (str(request_id), tenant_id),
                ).fetchone()
            return _row_to_revocation_request(row) if row else None

    def list_revocation_requests(
        self, status: str | None = None, *, tenant_id: str | None = None
    ) -> list[RevocationRequestRecord]:
        with self._db.lock:
            if tenant_id is not None:
                rows = self._db.conn.execute(
                    """SELECT r.* FROM revocation_requests r
                    JOIN virtual_keys k ON k.id = r.virtual_key_id
                    WHERE k.tenant_id = ? AND (? IS NULL OR r.status = ?)
                    ORDER BY r.created_at DESC""",
                    (tenant_id, status, status),
                ).fetchall()
            elif status is not None:
                rows = self._db.conn.execute(
                    "SELECT * FROM revocation_requests WHERE status = ? ORDER BY created_at DESC",
                    (status,),
                ).fetchall()
            else:
                rows = self._db.conn.execute(
                    "SELECT * FROM revocation_requests ORDER BY created_at DESC"
                ).fetchall()
            return [_row_to_revocation_request(row) for row in rows]

    def update_revocation_request(
        self, record: RevocationRequestRecord, *, tenant_id: str | None = None
    ) -> bool:
        with self._db.lock:
            cursor = self._db.conn.execute(
                """
                UPDATE revocation_requests SET
                    status = ?,
                    reviewed_by = ?,
                    review_notes = ?,
                    reviewed_at = ?
                WHERE id = ? AND (
                    ? IS NULL OR EXISTS (
                        SELECT 1 FROM virtual_keys k
                        WHERE k.id = revocation_requests.virtual_key_id AND k.tenant_id = ?
                    )
                )
                """,
                (
                    record.status,
                    record.reviewed_by,
                    record.review_notes,
                    record.reviewed_at.isoformat() if record.reviewed_at else None,
                    str(record.id),
                    tenant_id,
                    tenant_id,
                ),
            )
            self._db.conn.commit()
        return cursor.rowcount > 0

    def commit_revocation_review(
        self,
        request: RevocationRequestRecord,
        key: VirtualKeyRecord,
        audit_event: AuditEventRecord,
        *,
        tenant_id: str | None = None,
    ) -> bool:
        """Atomically change a pending review and, on approval, revoke its key."""
        with self._db.lock:
            self._db.conn.execute("BEGIN IMMEDIATE")
            try:
                review = self._db.conn.execute(
                    """
                    UPDATE revocation_requests SET
                        status = ?, reviewed_by = ?, review_notes = ?, reviewed_at = ?
                    WHERE id = ? AND virtual_key_id = ? AND status = 'pending'
                      AND EXISTS (
                          SELECT 1 FROM virtual_keys k
                          WHERE k.id = revocation_requests.virtual_key_id
                            AND (? IS NULL OR k.tenant_id = ?)
                      )
                    """,
                    (
                        request.status,
                        request.reviewed_by,
                        request.review_notes,
                        request.reviewed_at.isoformat() if request.reviewed_at else None,
                        str(request.id),
                        str(key.id),
                        tenant_id,
                        tenant_id,
                    ),
                )
                if review.rowcount != 1:
                    self._db.conn.rollback()
                    return False
                if request.status == "approved":
                    revoked = self._db.conn.execute(
                        """
                        UPDATE virtual_keys SET
                            is_active = 0, revoked_at = ?,
                            previous_key_hash = NULL, previous_key_expires_at = NULL,
                            updated_at = ?
                        WHERE id = ? AND is_active = 1 AND revoked_at IS NULL
                          AND (? IS NULL OR tenant_id = ?)
                        """,
                        (
                            key.revoked_at.isoformat() if key.revoked_at else None,
                            key.updated_at.isoformat(),
                            str(key.id),
                            tenant_id,
                            tenant_id,
                        ),
                    )
                    if revoked.rowcount != 1:
                        self._db.conn.rollback()
                        return False
                self._db.conn.execute(
                    """INSERT INTO audit_events (
                        id, tenant_id, actor_id, action, resource_type, resource_id,
                        before_state, after_state, request_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        str(audit_event.id),
                        audit_event.tenant_id,
                        audit_event.actor_id,
                        audit_event.action,
                        audit_event.resource_type,
                        audit_event.resource_id,
                        json.dumps(audit_event.before_state) if audit_event.before_state else None,
                        json.dumps(audit_event.after_state) if audit_event.after_state else None,
                        audit_event.request_id,
                        audit_event.created_at.isoformat(),
                    ),
                )
                self._db.conn.commit()
                return True
            except Exception:
                self._db.conn.rollback()
                raise

    def record_audit_event(self, event: AuditEventRecord) -> AuditEventRecord:
        with self._db.lock:
            self._db.conn.execute(
                """
                INSERT INTO audit_events (
                    id, tenant_id, actor_id, action, resource_type, resource_id,
                    before_state, after_state, request_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(event.id),
                    event.tenant_id,
                    event.actor_id,
                    event.action,
                    event.resource_type,
                    event.resource_id,
                    json.dumps(event.before_state) if event.before_state is not None else None,
                    json.dumps(event.after_state) if event.after_state is not None else None,
                    event.request_id,
                    event.created_at.isoformat(),
                ),
            )
            self._db.conn.commit()
        return event

    def list_audit_events(self, tenant_id: str | None = None) -> list[AuditEventRecord]:
        with self._db.lock:
            if tenant_id is not None:
                rows = self._db.conn.execute(
                    "SELECT * FROM audit_events WHERE tenant_id = ? ORDER BY created_at DESC",
                    (tenant_id,),
                ).fetchall()
            else:
                rows = self._db.conn.execute(
                    "SELECT * FROM audit_events ORDER BY created_at DESC"
                ).fetchall()
            return [_row_to_audit_event(row) for row in rows]

    def upsert_benchmark_result(self, record: ModelBenchmarkRecord) -> ModelBenchmarkRecord:
        record.validate()
        with self._db.lock:
            self._db.conn.execute(
                """
                INSERT INTO model_benchmark_results (
                    id, model_id, model_version, connection_id, task_type, complexity_level,
                    dataset_version, evaluation_version, quality_score, confidence_lower_bound,
                    sample_count, success_rate, schema_compliance_rate,
                    constraint_preservation_rate, input_tokens_avg, output_tokens_avg,
                    cost_micro_usd_avg, latency_p50_ms, latency_p95_ms, evaluated_at,
                    expires_at, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (
                    model_id, model_version, connection_id,
                    task_type, complexity_level, dataset_version
                ) DO UPDATE SET
                    evaluation_version = excluded.evaluation_version,
                    quality_score = excluded.quality_score,
                    confidence_lower_bound = excluded.confidence_lower_bound,
                    sample_count = excluded.sample_count,
                    success_rate = excluded.success_rate,
                    schema_compliance_rate = excluded.schema_compliance_rate,
                    constraint_preservation_rate = excluded.constraint_preservation_rate,
                    input_tokens_avg = excluded.input_tokens_avg,
                    output_tokens_avg = excluded.output_tokens_avg,
                    cost_micro_usd_avg = excluded.cost_micro_usd_avg,
                    latency_p50_ms = excluded.latency_p50_ms,
                    latency_p95_ms = excluded.latency_p95_ms,
                    evaluated_at = excluded.evaluated_at,
                    expires_at = excluded.expires_at,
                    status = excluded.status
                """,
                (
                    str(record.id),
                    record.model_id,
                    record.model_version,
                    record.connection_id,
                    record.task_type,
                    record.complexity_level,
                    record.dataset_version,
                    record.evaluation_version,
                    record.quality_score,
                    record.confidence_lower_bound,
                    record.sample_count,
                    record.success_rate,
                    record.schema_compliance_rate,
                    record.constraint_preservation_rate,
                    record.input_tokens_avg,
                    record.output_tokens_avg,
                    record.cost_micro_usd_avg,
                    record.latency_p50_ms,
                    record.latency_p95_ms,
                    record.evaluated_at.isoformat(),
                    record.expires_at.isoformat(),
                    record.status,
                ),
            )
            self._db.conn.commit()
        return record

    def list_benchmark_results(
        self, model_ids: list[str], task_type: str
    ) -> list[ModelBenchmarkRecord]:
        if not model_ids:
            return []
        placeholders = ", ".join("?" for _ in model_ids)
        with self._db.lock:
            rows = self._db.conn.execute(
                f"SELECT * FROM model_benchmark_results "  # noqa: S608
                f"WHERE model_id IN ({placeholders}) AND task_type = ?",
                (*model_ids, task_type),
            ).fetchall()
            return [
                ModelBenchmarkRecord(
                    id=UUID(r["id"]),
                    model_id=r["model_id"],
                    model_version=r["model_version"],
                    connection_id=r["connection_id"],
                    task_type=r["task_type"],
                    complexity_level=r["complexity_level"],
                    dataset_version=r["dataset_version"],
                    evaluation_version=r["evaluation_version"],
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
                    evaluated_at=datetime.fromisoformat(r["evaluated_at"]),
                    expires_at=datetime.fromisoformat(r["expires_at"]),
                    status=r["status"],
                )
                for r in rows
            ]

    def invalidate_model_benchmarks(
        self, model_id: str, *, model_version: str | None = None
    ) -> int:
        with self._db.lock:
            if model_version is None:
                cur = self._db.conn.execute(
                    "UPDATE model_benchmark_results SET status = 'INVALIDATED' WHERE model_id = ?",
                    (model_id,),
                )
            else:
                cur = self._db.conn.execute(
                    "UPDATE model_benchmark_results SET status = 'INVALIDATED' "
                    "WHERE model_id = ? AND model_version = ?",
                    (model_id, model_version),
                )
            self._db.conn.commit()
            return cur.rowcount

    def get_policy_scope(self, scope_type: str, scope_id: str) -> PolicyScopeRecord | None:
        with self._db.lock:
            row = self._db.conn.execute(
                "SELECT * FROM policy_scopes WHERE scope_type = ? AND scope_id = ?",
                (scope_type, scope_id),
            ).fetchone()
            if row is None:
                return None
            return PolicyScopeRecord(
                scope_type=row["scope_type"],
                scope_id=row["scope_id"],
                allowed_models=tuple(json.loads(row["allowed_models"]))
                if row["allowed_models"] is not None
                else None,
                allowed_providers=tuple(json.loads(row["allowed_providers"]))
                if row["allowed_providers"] is not None
                else None,
                allowed_routing_profiles=tuple(json.loads(row["allowed_routing_profiles"]))
                if row["allowed_routing_profiles"] is not None
                else None,
                max_input_tokens=row["max_input_tokens"],
                max_output_tokens=row["max_output_tokens"],
                max_cost_micro_usd=row["max_cost_micro_usd"],
                force_prompt_policy=row["force_prompt_policy"],
                allow_caching=bool(row["allow_caching"]),
                updated_at=datetime.fromisoformat(row["updated_at"]),
            )

    def upsert_policy_scope(self, record: PolicyScopeRecord) -> PolicyScopeRecord:
        now = record.updated_at or datetime.now(UTC)
        with self._db.lock:
            self._db.conn.execute(
                """
                INSERT INTO policy_scopes (
                    scope_type, scope_id, allowed_models, allowed_providers,
                    allowed_routing_profiles, max_input_tokens, max_output_tokens,
                    max_cost_micro_usd, force_prompt_policy, allow_caching, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (scope_type, scope_id) DO UPDATE SET
                    allowed_models = excluded.allowed_models,
                    allowed_providers = excluded.allowed_providers,
                    allowed_routing_profiles = excluded.allowed_routing_profiles,
                    max_input_tokens = excluded.max_input_tokens,
                    max_output_tokens = excluded.max_output_tokens,
                    max_cost_micro_usd = excluded.max_cost_micro_usd,
                    force_prompt_policy = excluded.force_prompt_policy,
                    allow_caching = excluded.allow_caching,
                    updated_at = excluded.updated_at
                """,
                (
                    record.scope_type,
                    record.scope_id,
                    json.dumps(list(record.allowed_models))
                    if record.allowed_models is not None
                    else None,
                    json.dumps(list(record.allowed_providers))
                    if record.allowed_providers is not None
                    else None,
                    json.dumps(list(record.allowed_routing_profiles))
                    if record.allowed_routing_profiles is not None
                    else None,
                    record.max_input_tokens,
                    record.max_output_tokens,
                    record.max_cost_micro_usd,
                    record.force_prompt_policy,
                    int(record.allow_caching),
                    now.isoformat(),
                ),
            )
            self._db.conn.commit()
        return record
