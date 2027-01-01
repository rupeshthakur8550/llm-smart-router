import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID, uuid4

from llm_playground.api.base import DiscoveredModel

# ponytail: fixed 10% low-balance zone; make it a per-key column if tenants need to tune it.
LOW_BALANCE_FRACTION = 0.10


def budget_admits(budget: int | None, used: int, reserved: int) -> bool:
    """Soft-budget admission rule shared by every DAO.

    - No headroom left (used + in-flight >= budget): refuse.
    - Low-balance zone (headroom <= 10% of budget): only ONE request may be in flight.
      Whoever reserves first runs to completion; others are refused until it settles.
    - Otherwise admit, even if this request's estimate overruns what is left.
    """
    if budget is None:
        return True
    headroom = budget - used - reserved
    if headroom <= 0:
        return False
    return reserved == 0 or headroom > budget * LOW_BALANCE_FRACTION


@dataclass(slots=True)
class TenantRecord:
    id: str
    name: str
    is_active: bool
    created_at: datetime


@dataclass(slots=True)
class ProjectRecord:
    id: str
    tenant_id: str
    name: str
    is_active: bool
    created_at: datetime


@dataclass(slots=True)
class ConnectionRecord:
    """Data record representing a row in `llm_connections`."""

    id: UUID
    provider_code: str
    connection_name: str
    base_url: str | None
    encrypted_api_key: str
    masked_api_key: str
    additional_config: dict[str, object]
    connection_status: str
    last_verified_at: datetime | None
    created_at: datetime
    updated_at: datetime
    tenant_id: str = "default"
    connection_version: int = 1


@dataclass(slots=True)
class CapabilityVerificationRecord:
    """Capability-specific verification row for a (connection_id, model_id, capability) tuple."""

    id: UUID
    connection_id: UUID
    connection_version: int
    model_id: str
    capability: str
    status: str  # UNVERIFIED | VERIFIED | FAILED | STALE | UNSUPPORTED
    verified_at: datetime | None
    expires_at: datetime | None
    probe_version: str = "v1"
    latency_ms: int | None = None
    failure_code: str | None = None


@dataclass(slots=True)
class ModelRecord:
    """Data record representing a row in `llm_models`."""

    id: UUID
    connection_id: UUID
    provider_code: str
    model_id: str
    display_name: str
    model_type: str
    context_window: int | None
    capabilities: dict[str, bool]
    access_status: str
    is_enabled: bool
    metadata: dict[str, object]
    last_synced_at: datetime
    last_test_latency_ms: int | None = None
    last_tested_at: datetime | None = None


@dataclass(slots=True)
class VirtualKeyRecord:
    """Data record representing a row in `virtual_keys`."""

    id: UUID
    name: str
    key_prefix: str
    key_hash: str
    allowed_models: list[str]
    allowed_providers: list[str]
    max_tokens_budget: int | None
    tokens_used: int
    max_cost_micro_usd: int | None
    cost_used_micro_usd: int
    reserved_cost_micro_usd: int
    rpm_limit: int | None
    burst_capacity: int | None
    per_user_rpm_limit: int | None
    per_user_token_budget: int | None
    is_active: bool
    expires_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime
    updated_at: datetime
    tenant_id: str = "default"
    project_id: str = "default"
    owner_user_id: str = "anonymous"
    previous_key_hash: str | None = None
    previous_key_expires_at: datetime | None = None
    reserved_tokens: int = 0
    tpm_limit: int | None = None
    max_concurrent_requests: int | None = None
    max_input_tokens: int | None = None
    max_output_tokens: int | None = None
    prompt_policy: str = "raw"


@dataclass(slots=True)
class UsageLogRecord:
    """Immutable usage ledger record representing a row in `usage_logs`."""

    id: UUID
    virtual_key_id: UUID
    user_id: str
    model: str
    provider_code: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    reserved_cost_micro_usd: int
    actual_cost_micro_usd: int
    status: str
    created_at: datetime
    request_id: str = ""
    tenant_id: str = "default"
    project_id: str = "default"
    reserved_tokens: int = 0
    price_version: str = ""


@dataclass(slots=True)
class RevocationRequestRecord:
    """Data record representing a row in `revocation_requests`."""

    id: UUID
    virtual_key_id: UUID
    requested_by: str
    reason: str
    status: str
    reviewed_by: str | None
    review_notes: str | None
    created_at: datetime
    reviewed_at: datetime | None


@dataclass(slots=True)
class AuditEventRecord:
    """Immutable management-plane audit log record."""

    id: UUID
    tenant_id: str
    actor_id: str
    action: str
    resource_type: str
    resource_id: str
    before_state: dict[str, object] | None
    after_state: dict[str, object] | None
    request_id: str
    created_at: datetime


@dataclass(slots=True)
class ModelBenchmarkRecord:
    """Versioned task-specific quality and operational benchmark evidence (P3.2)."""

    id: UUID
    model_id: str
    model_version: str
    connection_id: str
    task_type: str
    complexity_level: str
    dataset_version: str
    evaluation_version: str
    quality_score: float
    confidence_lower_bound: float
    sample_count: int
    success_rate: float
    schema_compliance_rate: float
    constraint_preservation_rate: float
    input_tokens_avg: int
    output_tokens_avg: int
    cost_micro_usd_avg: int
    latency_p50_ms: int
    latency_p95_ms: int
    evaluated_at: datetime
    expires_at: datetime
    status: str = "ACTIVE"

    def validate(self) -> None:
        """Reject malformed or poisoned benchmark metrics before persistence."""
        for name, val in (
            ("quality_score", self.quality_score),
            ("confidence_lower_bound", self.confidence_lower_bound),
            ("success_rate", self.success_rate),
            ("schema_compliance_rate", self.schema_compliance_rate),
            ("constraint_preservation_rate", self.constraint_preservation_rate),
        ):
            if not (0.0 <= val <= 1.0):
                raise ValueError(f"Benchmark {name} must be in [0.0, 1.0], got {val}")
        if self.confidence_lower_bound > self.quality_score + 1e-9:
            raise ValueError("confidence_lower_bound cannot exceed quality_score")
        if self.sample_count < 1:
            raise ValueError("Benchmark sample_count must be >= 1")
        if not self.dataset_version.strip() or not self.evaluation_version.strip():
            raise ValueError("Benchmark dataset_version and evaluation_version are required")


@dataclass(slots=True)
class PolicyScopeRecord:
    """Persisted Platform, Tenant, or Project governance policy constraints."""

    scope_type: str  # "platform" | "tenant" | "project"
    scope_id: str
    allowed_models: tuple[str, ...] | None = None
    allowed_providers: tuple[str, ...] | None = None
    allowed_routing_profiles: tuple[str, ...] | None = None
    max_input_tokens: int | None = None
    max_output_tokens: int | None = None
    max_cost_micro_usd: int | None = None
    force_prompt_policy: str | None = None
    allow_caching: bool = True
    updated_at: datetime | None = None


class ConnectionDAO(Protocol):
    """Data Access Object interface for tenants, connections, models, keys, and ledgers."""

    def create_tenant(self, record: TenantRecord) -> TenantRecord: ...
    def get_tenant(self, tenant_id: str) -> TenantRecord | None: ...
    def list_tenants(self, *, tenant_id: str | None = None) -> list[TenantRecord]: ...
    def create_project(self, record: ProjectRecord) -> ProjectRecord: ...
    def get_project(
        self, project_id: str, *, tenant_id: str | None = None
    ) -> ProjectRecord | None: ...
    def list_projects(self, tenant_id: str) -> list[ProjectRecord]: ...

    def add_connection(self, record: ConnectionRecord) -> ConnectionRecord: ...
    def update_connection(
        self, record: ConnectionRecord, *, tenant_id: str | None = None
    ) -> bool: ...
    def get_connection(
        self, connection_id: UUID, *, tenant_id: str | None = None
    ) -> ConnectionRecord | None: ...
    def list_connections(self, *, tenant_id: str | None = None) -> list[ConnectionRecord]: ...
    def delete_connection(self, connection_id: UUID, *, tenant_id: str | None = None) -> bool: ...

    def upsert_models(
        self,
        connection: ConnectionRecord,
        discovered: list[DiscoveredModel],
    ) -> list[ModelRecord]: ...
    def update_model_access_status(
        self,
        connection_id: UUID,
        model_id: str,
        access_status: str,
        *,
        latency_ms: int | None = None,
        tenant_id: str | None = None,
    ) -> bool: ...
    def invalidate_connection_models(
        self,
        connection_id: UUID,
        *,
        tenant_id: str | None = None,
    ) -> int: ...
    def upsert_capability_verification(
        self,
        record: CapabilityVerificationRecord,
    ) -> CapabilityVerificationRecord: ...
    def get_capability_verification(
        self,
        connection_id: UUID,
        model_id: str,
        capability: str,
    ) -> CapabilityVerificationRecord | None: ...
    def list_capability_verifications(
        self,
        connection_ids: list[UUID],
        capability: str,
    ) -> dict[tuple[UUID, str], CapabilityVerificationRecord]: ...
    def list_models(
        self,
        connection_id: UUID | None = None,
        *,
        tenant_id: str | None = None,
    ) -> list[ModelRecord]: ...
    def get_model(self, connection_id: UUID, model_id: str) -> ModelRecord | None: ...
    def find_connection_for_model(
        self,
        model_id: str,
        *,
        tenant_id: str | None = None,
        allowed_providers: list[str] | None = None,
    ) -> ConnectionRecord | None: ...

    def create_virtual_key(self, record: VirtualKeyRecord) -> VirtualKeyRecord: ...
    def get_virtual_key(
        self, key_id: UUID, *, tenant_id: str | None = None
    ) -> VirtualKeyRecord | None: ...
    def get_virtual_key_by_hash(self, key_hash: str) -> VirtualKeyRecord | None: ...
    def list_virtual_keys(self, *, tenant_id: str | None = None) -> list[VirtualKeyRecord]: ...
    def update_virtual_key(
        self, record: VirtualKeyRecord, *, tenant_id: str | None = None
    ) -> bool: ...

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
    ) -> UUID | None: ...
    def settle_usage(
        self,
        log: UsageLogRecord,
        *,
        reservation_id: UUID | None = None,
    ) -> None: ...
    def release_reservation(
        self,
        key_id: UUID,
        amount_micro_usd: int,
        *,
        reserve_tokens: int = 0,
        reservation_id: UUID | None = None,
    ) -> None: ...
    def mark_reservation_in_flight(self, reservation_id: UUID) -> bool: ...
    def mark_reservation_uncertain(self, reservation_id: UUID) -> bool: ...
    def reconcile_uncertain_usage(
        self,
        reservation_id: UUID,
        *,
        reconciliation_id: UUID,
        model: str,
        provider_code: str,
        actual_tokens: int,
        actual_cost_micro_usd: int,
    ) -> bool: ...
    def expire_stale_reservations(self) -> int: ...
    def prune_terminal_reservations(self, *, older_than_seconds: int = 86400) -> int: ...
    def reset_usage(self, key_id: UUID, *, tenant_id: str | None = None) -> bool: ...
    def get_user_tokens_used(self, key_id: UUID, user_id: str) -> int: ...
    def list_usage_logs(self, key_id: UUID) -> list[UsageLogRecord]: ...
    def list_usage_logs_filtered(
        self, *, tenant_id: str | None = None, limit: int = 500
    ) -> list[UsageLogRecord]: ...
    def list_reservation_summaries(
        self, *, tenant_id: str | None = None, limit: int = 200
    ) -> list[dict[str, object]]: ...

    def create_revocation_request(
        self, record: RevocationRequestRecord
    ) -> RevocationRequestRecord: ...
    def get_revocation_request(
        self, request_id: UUID, *, tenant_id: str | None = None
    ) -> RevocationRequestRecord | None: ...
    def list_revocation_requests(
        self, status: str | None = None, *, tenant_id: str | None = None
    ) -> list[RevocationRequestRecord]: ...
    def update_revocation_request(
        self, record: RevocationRequestRecord, *, tenant_id: str | None = None
    ) -> bool: ...
    def commit_revocation_review(
        self,
        request: RevocationRequestRecord,
        key: VirtualKeyRecord,
        audit_event: AuditEventRecord,
        *,
        tenant_id: str | None = None,
    ) -> bool: ...

    def record_audit_event(self, event: AuditEventRecord) -> AuditEventRecord: ...
    def list_audit_events(self, tenant_id: str | None = None) -> list[AuditEventRecord]: ...
    def upsert_benchmark_result(self, record: ModelBenchmarkRecord) -> ModelBenchmarkRecord: ...
    def list_benchmark_results(
        self, model_ids: list[str], task_type: str
    ) -> list[ModelBenchmarkRecord]: ...
    def invalidate_model_benchmarks(
        self, model_id: str, *, model_version: str | None = None
    ) -> int: ...
    def get_policy_scope(self, scope_type: str, scope_id: str) -> PolicyScopeRecord | None: ...
    def upsert_policy_scope(self, record: PolicyScopeRecord) -> PolicyScopeRecord: ...


@dataclass
class InMemoryDAO:
    """Thread-safe in-memory DAO implementation for fast isolated unit tests."""

    capability_verifications: dict[tuple[UUID, str, str], CapabilityVerificationRecord] = field(
        default_factory=dict
    )
    tenants: dict[str, TenantRecord] = field(default_factory=dict)
    projects: dict[str, ProjectRecord] = field(default_factory=dict)
    connections: dict[UUID, ConnectionRecord] = field(default_factory=dict)
    models: dict[tuple[UUID, str], ModelRecord] = field(default_factory=dict)
    virtual_keys: dict[UUID, VirtualKeyRecord] = field(default_factory=dict)
    usage_logs: list[UsageLogRecord] = field(default_factory=list)
    revocation_requests: dict[UUID, RevocationRequestRecord] = field(default_factory=dict)
    audit_events: list[AuditEventRecord] = field(default_factory=list)
    benchmark_results: dict[tuple[str, str, str, str, str, str], ModelBenchmarkRecord] = field(
        default_factory=dict
    )
    policy_scopes: dict[tuple[str, str], PolicyScopeRecord] = field(default_factory=dict)
    usage_reset_at: dict[UUID, datetime] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        now = datetime.now(UTC)
        self.tenants.setdefault(
            "default",
            TenantRecord(id="default", name="Default Organization", is_active=True, created_at=now),
        )
        self.projects.setdefault(
            "default",
            ProjectRecord(
                id="default",
                tenant_id="default",
                name="Default Project",
                is_active=True,
                created_at=now,
            ),
        )

    def create_tenant(self, record: TenantRecord) -> TenantRecord:
        self.tenants[record.id] = record
        return record

    def get_tenant(self, tenant_id: str) -> TenantRecord | None:
        return self.tenants.get(tenant_id)

    def list_tenants(self, *, tenant_id: str | None = None) -> list[TenantRecord]:
        return [t for t in self.tenants.values() if tenant_id is None or t.id == tenant_id]

    def create_project(self, record: ProjectRecord) -> ProjectRecord:
        self.projects[record.id] = record
        return record

    def get_project(self, project_id: str, *, tenant_id: str | None = None) -> ProjectRecord | None:
        proj = self.projects.get(project_id)
        if proj is None:
            return None
        if tenant_id is not None and proj.tenant_id != tenant_id:
            return None
        return proj

    def list_projects(self, tenant_id: str) -> list[ProjectRecord]:
        return [p for p in self.projects.values() if p.tenant_id == tenant_id]

    def add_connection(self, record: ConnectionRecord) -> ConnectionRecord:
        self.connections[record.id] = record
        return record

    def update_connection(self, record: ConnectionRecord, *, tenant_id: str | None = None) -> bool:
        if self.get_connection(record.id, tenant_id=tenant_id) is None:
            return False
        self.connections[record.id] = record
        return True

    def get_connection(
        self, connection_id: UUID, *, tenant_id: str | None = None
    ) -> ConnectionRecord | None:
        connection = self.connections.get(connection_id)
        return (
            connection
            if connection and (tenant_id is None or connection.tenant_id == tenant_id)
            else None
        )

    def list_connections(self, *, tenant_id: str | None = None) -> list[ConnectionRecord]:
        return [
            c for c in self.connections.values() if tenant_id is None or c.tenant_id == tenant_id
        ]

    def delete_connection(self, connection_id: UUID, *, tenant_id: str | None = None) -> bool:
        if self.get_connection(connection_id, tenant_id=tenant_id) is None:
            return False
        del self.connections[connection_id]
        keys_to_delete = [key for key in self.models if key[0] == connection_id]
        for key in keys_to_delete:
            del self.models[key]
        return True

    def upsert_models(
        self,
        connection: ConnectionRecord,
        discovered: list[DiscoveredModel],
    ) -> list[ModelRecord]:
        now = datetime.now(UTC)
        results: list[ModelRecord] = []
        for item in discovered:
            key = (connection.id, item.model_id)
            existing = self.models.get(key)
            metadata = {
                **item.metadata,
                **({"owned_by": item.owned_by} if item.owned_by else {}),
            }
            if existing:
                existing.display_name = item.display_name
                existing.model_type = item.model_type
                existing.context_window = item.context_window
                existing.capabilities = dict(item.capabilities)
                existing.metadata = metadata
                existing.last_synced_at = now
                results.append(existing)
            else:
                record = ModelRecord(
                    id=uuid4(),
                    connection_id=connection.id,
                    provider_code=connection.provider_code,
                    model_id=item.model_id,
                    display_name=item.display_name,
                    model_type=item.model_type,
                    context_window=item.context_window,
                    capabilities=dict(item.capabilities),
                    access_status="DISCOVERED",
                    is_enabled=True,
                    metadata=metadata,
                    last_synced_at=now,
                )
                self.models[key] = record
                results.append(record)
        return results

    def list_models(
        self,
        connection_id: UUID | None = None,
        *,
        tenant_id: str | None = None,
    ) -> list[ModelRecord]:
        items = list(self.models.values())
        if connection_id is not None:
            items = [m for m in items if m.connection_id == connection_id]
        if tenant_id is not None:
            allowed_conns = {c.id for c in self.connections.values() if c.tenant_id == tenant_id}
            items = [m for m in items if m.connection_id in allowed_conns]
        return items

    def get_model(self, connection_id: UUID, model_id: str) -> ModelRecord | None:
        return self.models.get((connection_id, model_id))

    def update_model_access_status(
        self,
        connection_id: UUID,
        model_id: str,
        access_status: str,
        *,
        latency_ms: int | None = None,
        tenant_id: str | None = None,
    ) -> bool:
        if self.get_connection(connection_id, tenant_id=tenant_id) is None:
            return False
        model = self.models.get((connection_id, model_id))
        if model is not None:
            model.access_status = access_status
            model.last_test_latency_ms = latency_ms
            model.last_tested_at = datetime.now(UTC)
            return True
        return False

    def invalidate_connection_models(
        self,
        connection_id: UUID,
        *,
        tenant_id: str | None = None,
    ) -> int:
        if self.get_connection(connection_id, tenant_id=tenant_id) is None:
            return 0
        count = 0
        for (cid, _), model in self.models.items():
            if cid == connection_id:
                model.access_status = "DISCOVERED"
                model.last_test_latency_ms = None
                model.last_tested_at = None
                count += 1
        for (cid, _, _), cap in self.capability_verifications.items():
            if cid == connection_id:
                cap.status = "STALE"
        return count

    def upsert_capability_verification(
        self,
        record: CapabilityVerificationRecord,
    ) -> CapabilityVerificationRecord:
        key = (record.connection_id, record.model_id, record.capability)
        self.capability_verifications[key] = record
        return record

    def get_capability_verification(
        self,
        connection_id: UUID,
        model_id: str,
        capability: str,
    ) -> CapabilityVerificationRecord | None:
        return self.capability_verifications.get((connection_id, model_id, capability))

    def list_capability_verifications(
        self,
        connection_ids: list[UUID],
        capability: str,
    ) -> dict[tuple[UUID, str], CapabilityVerificationRecord]:
        wanted = set(connection_ids)
        return {
            (cid, mid): rec
            for (cid, mid, cap), rec in self.capability_verifications.items()
            if cid in wanted and cap == capability
        }

    def find_connection_for_model(
        self,
        model_id: str,
        *,
        tenant_id: str | None = None,
        allowed_providers: list[str] | None = None,
    ) -> ConnectionRecord | None:
        candidates = sorted(
            self.models.items(),
            key=lambda item: item[1].access_status != "VERIFIED",
        )
        for (conn_id, m_id), model in candidates:
            if m_id == model_id and model.is_enabled:
                conn = self.connections.get(conn_id)
                if (
                    conn is not None
                    and (tenant_id is None or conn.tenant_id == tenant_id)
                    and (not allowed_providers or conn.provider_code in allowed_providers)
                ):
                    return conn
        return None

    def create_virtual_key(self, record: VirtualKeyRecord) -> VirtualKeyRecord:
        self.virtual_keys[record.id] = record
        return record

    def get_virtual_key(
        self, key_id: UUID, *, tenant_id: str | None = None
    ) -> VirtualKeyRecord | None:
        key = self.virtual_keys.get(key_id)
        return key if key and (tenant_id is None or key.tenant_id == tenant_id) else None

    def get_virtual_key_by_hash(self, key_hash: str) -> VirtualKeyRecord | None:
        now = datetime.now(UTC)
        for key in self.virtual_keys.values():
            if key.key_hash == key_hash:
                return key
            if (
                key.previous_key_hash == key_hash
                and key.previous_key_expires_at is not None
                and key.previous_key_expires_at > now
            ):
                return key
        return None

    def list_virtual_keys(self, *, tenant_id: str | None = None) -> list[VirtualKeyRecord]:
        return [
            k for k in self.virtual_keys.values() if tenant_id is None or k.tenant_id == tenant_id
        ]

    def update_virtual_key(self, record: VirtualKeyRecord, *, tenant_id: str | None = None) -> bool:
        if self.get_virtual_key(record.id, tenant_id=tenant_id) is None:
            return False
        self.virtual_keys[record.id] = record
        return True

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
        with self._lock:
            key = self.virtual_keys.get(key_id)
            if key is None or not key.is_active or key.revoked_at is not None:
                return None
            if not budget_admits(
                key.max_cost_micro_usd, key.cost_used_micro_usd, key.reserved_cost_micro_usd
            ) or not budget_admits(key.max_tokens_budget, key.tokens_used, key.reserved_tokens):
                return None
            key.reserved_cost_micro_usd += amount_micro_usd
            key.reserved_tokens += reserve_tokens
            return reservation_id or uuid4()

    def settle_usage(
        self,
        log: UsageLogRecord,
        *,
        reservation_id: UUID | None = None,
    ) -> None:
        with self._lock:
            self.usage_logs.append(log)
            key = self.virtual_keys.get(log.virtual_key_id)
            if key is not None:
                key.reserved_cost_micro_usd = max(
                    0, key.reserved_cost_micro_usd - log.reserved_cost_micro_usd
                )
                key.reserved_tokens = max(0, key.reserved_tokens - log.reserved_tokens)
                key.tokens_used += log.total_tokens
                key.cost_used_micro_usd += log.actual_cost_micro_usd
                key.updated_at = log.created_at

    def release_reservation(
        self,
        key_id: UUID,
        amount_micro_usd: int,
        *,
        reserve_tokens: int = 0,
        reservation_id: UUID | None = None,
    ) -> None:
        with self._lock:
            key = self.virtual_keys.get(key_id)
            if key is not None:
                key.reserved_cost_micro_usd = max(0, key.reserved_cost_micro_usd - amount_micro_usd)
                key.reserved_tokens = max(0, key.reserved_tokens - reserve_tokens)

    def mark_reservation_in_flight(self, reservation_id: UUID) -> bool:
        return True

    def mark_reservation_uncertain(self, reservation_id: UUID) -> bool:
        return True

    def expire_stale_reservations(self) -> int:
        return 0

    def prune_terminal_reservations(self, *, older_than_seconds: int = 86400) -> int:
        return 0

    def reset_usage(self, key_id: UUID, *, tenant_id: str | None = None) -> bool:
        with self._lock:
            key = self.virtual_keys.get(key_id)
            if key is None or (tenant_id is not None and key.tenant_id != tenant_id):
                return False
            key.tokens_used = 0
            key.cost_used_micro_usd = 0
            self.usage_reset_at[key_id] = datetime.now(UTC)
            return True

    def get_user_tokens_used(self, key_id: UUID, user_id: str) -> int:
        since = self.usage_reset_at.get(key_id)
        return sum(
            log.total_tokens
            for log in self.usage_logs
            if log.virtual_key_id == key_id
            and log.user_id == user_id
            and (since is None or log.created_at > since)
        )

    def list_usage_logs(self, key_id: UUID) -> list[UsageLogRecord]:
        return [log for log in self.usage_logs if log.virtual_key_id == key_id]

    def list_usage_logs_filtered(
        self, *, tenant_id: str | None = None, limit: int = 500
    ) -> list[UsageLogRecord]:
        logs = [log for log in self.usage_logs if tenant_id is None or log.tenant_id == tenant_id]
        logs.sort(key=lambda r: r.created_at, reverse=True)
        return logs[: max(1, min(limit, 2000))]

    def list_reservation_summaries(
        self, *, tenant_id: str | None = None, limit: int = 200
    ) -> list[dict[str, object]]:
        return []

    def create_revocation_request(self, record: RevocationRequestRecord) -> RevocationRequestRecord:
        self.revocation_requests[record.id] = record
        return record

    def get_revocation_request(
        self, request_id: UUID, *, tenant_id: str | None = None
    ) -> RevocationRequestRecord | None:
        record = self.revocation_requests.get(request_id)
        if record is None:
            return None
        return record if self.get_virtual_key(record.virtual_key_id, tenant_id=tenant_id) else None

    def list_revocation_requests(
        self, status: str | None = None, *, tenant_id: str | None = None
    ) -> list[RevocationRequestRecord]:
        items = list(self.revocation_requests.values())
        if tenant_id is not None:
            items = [
                r for r in items if self.get_virtual_key(r.virtual_key_id, tenant_id=tenant_id)
            ]
        if status is not None:
            return [r for r in items if r.status == status]
        return items

    def update_revocation_request(
        self, record: RevocationRequestRecord, *, tenant_id: str | None = None
    ) -> bool:
        if self.get_revocation_request(record.id, tenant_id=tenant_id) is None:
            return False
        self.revocation_requests[record.id] = record
        return True

    def commit_revocation_review(
        self,
        request: RevocationRequestRecord,
        key: VirtualKeyRecord,
        audit_event: AuditEventRecord,
        *,
        tenant_id: str | None = None,
    ) -> bool:
        """Commit a review and optional key revocation under one in-memory lock."""
        with self._lock:
            current = self.get_revocation_request(request.id, tenant_id=tenant_id)
            stored_key = self.get_virtual_key(key.id, tenant_id=tenant_id)
            if (
                current is None
                or current.status != "pending"
                or stored_key is None
                or current.virtual_key_id != key.id
            ):
                return False
            self.revocation_requests[request.id] = request
            if request.status == "approved":
                self.virtual_keys[key.id] = key
            self.audit_events.append(audit_event)
            return True

    def record_audit_event(self, event: AuditEventRecord) -> AuditEventRecord:
        self.audit_events.append(event)
        return event

    def list_audit_events(self, tenant_id: str | None = None) -> list[AuditEventRecord]:
        if tenant_id is not None:
            return [e for e in self.audit_events if e.tenant_id == tenant_id]
        return list(self.audit_events)

    def upsert_benchmark_result(self, record: ModelBenchmarkRecord) -> ModelBenchmarkRecord:
        record.validate()
        key = (
            record.model_id,
            record.model_version,
            record.connection_id,
            record.task_type,
            record.complexity_level,
            record.dataset_version,
        )
        with self._lock:
            self.benchmark_results[key] = record
        return record

    def list_benchmark_results(
        self, model_ids: list[str], task_type: str
    ) -> list[ModelBenchmarkRecord]:
        if not model_ids:
            return []
        wanted = set(model_ids)
        with self._lock:
            return [
                r
                for r in self.benchmark_results.values()
                if r.model_id in wanted and r.task_type == task_type
            ]

    def invalidate_model_benchmarks(
        self, model_id: str, *, model_version: str | None = None
    ) -> int:
        count = 0
        with self._lock:
            for r in self.benchmark_results.values():
                if r.model_id == model_id and (
                    model_version is None or r.model_version == model_version
                ):
                    r.status = "INVALIDATED"
                    count += 1
        return count

    def get_policy_scope(self, scope_type: str, scope_id: str) -> PolicyScopeRecord | None:
        with self._lock:
            return self.policy_scopes.get((scope_type, scope_id))

    def upsert_policy_scope(self, record: PolicyScopeRecord) -> PolicyScopeRecord:
        with self._lock:
            self.policy_scopes[(record.scope_type, record.scope_id)] = record
        return record
