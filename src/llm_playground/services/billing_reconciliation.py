"""External provider billing reconciliation adapters and idempotent reconciliation service."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID, uuid4, uuid5

from llm_playground.dao.base import AuditEventRecord, ConnectionDAO
from llm_playground.middleware.request_id import get_current_request_id
from llm_playground.services.governance_service import GovernanceService

_RECON_NAMESPACE = UUID("8d8e6c6b-5241-4a7e-9c2f-4e6f1e4f2c11")


@dataclass(frozen=True, slots=True)
class ExternalUsageRecord:
    """Normalized provider-reported usage & cost record (never overwrites internal ledger)."""

    provider_code: str
    external_id: str
    request_id: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_micro_usd: int
    currency: str = "USD"
    granularity: Literal["request", "aggregate"] = "request"
    provider_request_id: str | None = None
    provider_account_id: str | None = None
    usage_period: str | None = None
    reported_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class BillingMismatchItem:
    """Audit record of a discrepancy between internal estimate and provider billing."""

    request_id: str
    provider_code: str
    model: str
    internal_cost_micro_usd: int | None
    external_cost_micro_usd: int
    delta_micro_usd: int | None
    reason: str


@dataclass(frozen=True, slots=True)
class ReconciliationSummary:
    """Result summary for one external billing reconciliation batch."""

    total_records: int
    reconciled_uncertain: int
    matched: int
    mismatched: int
    missing_internal: int
    aggregate_variances: int
    duplicate_ignored: int
    mismatches: tuple[BillingMismatchItem, ...]


class ProviderBillingAdapter(ABC):
    """Base interface for retrieving normalized usage/cost records from provider billing APIs."""

    provider_code: str
    supports_billing_api: bool = True

    @abstractmethod
    def parse_usage_payload(self, payload: dict[str, Any]) -> list[ExternalUsageRecord]:
        """Normalize a provider billing API payload into ExternalUsageRecord entries."""


class OpenAIUsageBillingAdapter(ProviderBillingAdapter):
    """Normalizes OpenAI organization usage/cost buckets into integer micro-USD."""

    provider_code = "openai"
    supports_billing_api = True

    def parse_usage_payload(self, payload: dict[str, Any]) -> list[ExternalUsageRecord]:
        records: list[ExternalUsageRecord] = []
        for item in payload.get("data", []):
            ext_id = str(item.get("id") or item.get("request_id") or "")
            req_id = str(item.get("request_id") or ext_id)
            if not ext_id:
                continue
            p_tok = int(item.get("input_tokens", 0))
            c_tok = int(item.get("output_tokens", 0))
            cost_usd = float(item.get("cost_usd", 0.0))
            ts_raw = item.get("start_time")
            reported_at = (
                datetime.fromtimestamp(int(ts_raw), tz=UTC)
                if isinstance(ts_raw, (int, float))
                else None
            )
            records.append(
                ExternalUsageRecord(
                    provider_code=self.provider_code,
                    external_id=ext_id,
                    request_id=req_id,
                    model=str(item.get("model") or "unknown"),
                    prompt_tokens=p_tok,
                    completion_tokens=c_tok,
                    total_tokens=p_tok + c_tok,
                    cost_micro_usd=max(0, round(cost_usd * 1_000_000)),
                    currency=str(item.get("currency") or "USD").upper(),
                    reported_at=reported_at,
                )
            )
        return records


class AnthropicUsageBillingAdapter(ProviderBillingAdapter):
    """Normalizes Anthropic organization usage/cost report entries."""

    provider_code = "anthropic"
    supports_billing_api = True

    def parse_usage_payload(self, payload: dict[str, Any]) -> list[ExternalUsageRecord]:
        records: list[ExternalUsageRecord] = []
        for item in payload.get("data", []):
            ext_id = str(item.get("id") or item.get("request_id") or "")
            req_id = str(item.get("request_id") or ext_id)
            if not ext_id:
                continue
            p_tok = int(item.get("input_tokens", 0))
            c_tok = int(item.get("output_tokens", 0))
            cost_cents = float(item.get("cost_cents", 0.0))
            records.append(
                ExternalUsageRecord(
                    provider_code=self.provider_code,
                    external_id=ext_id,
                    request_id=req_id,
                    model=str(item.get("model") or "unknown"),
                    prompt_tokens=p_tok,
                    completion_tokens=c_tok,
                    total_tokens=p_tok + c_tok,
                    cost_micro_usd=max(0, round(cost_cents * 10_000)),
                    currency="USD",
                )
            )
        return records


class UnsupportedBillingAdapter(ProviderBillingAdapter):
    """Explicit marker for providers/self-hosted engines without an external billing API."""

    supports_billing_api = False

    def __init__(self, provider_code: str) -> None:
        self.provider_code = provider_code

    def parse_usage_payload(self, payload: dict[str, Any]) -> list[ExternalUsageRecord]:
        return []


class BillingReconciliationService:
    """Idempotent external billing reconciler preserving internal ledger integrity."""

    def __init__(self, *, dao: ConnectionDAO, governance: GovernanceService) -> None:
        self._dao = dao
        self._gov = governance
        self._seen_external_ids: set[tuple[str, str]] = set()

    def reconcile_external_records(
        self,
        records: list[ExternalUsageRecord],
        *,
        tenant_id: str,
        reservation_map: dict[str, UUID],
        internal_costs_by_request: dict[str, int] | None = None,
        tolerance_micro_usd: int = 100,
    ) -> ReconciliationSummary:
        reconciled_uncertain = 0
        matched = 0
        mismatched = 0
        missing_internal = 0
        aggregate_variances = 0
        duplicate_ignored = 0
        mismatches: list[BillingMismatchItem] = []
        internal_map = internal_costs_by_request or {}

        for rec in records:
            dedup_key = (rec.provider_code, rec.external_id)
            if dedup_key in self._seen_external_ids:
                duplicate_ignored += 1
                continue
            self._seen_external_ids.add(dedup_key)

            # Aggregate billing data must NEVER be attributed to an individual reservation.
            if rec.granularity == "aggregate":
                aggregate_variances += 1
                mismatches.append(
                    BillingMismatchItem(
                        request_id=rec.request_id,
                        provider_code=rec.provider_code,
                        model=rec.model,
                        internal_cost_micro_usd=None,
                        external_cost_micro_usd=rec.cost_micro_usd,
                        delta_micro_usd=None,
                        reason="aggregate_variance",
                    )
                )
                continue

            res_id = reservation_map.get(rec.request_id)
            if res_id is not None:
                recon_uuid = uuid5(_RECON_NAMESPACE, f"{rec.provider_code}:{rec.external_id}")
                applied = self._gov.reconcile_verified_usage(
                    res_id,
                    reconciliation_id=recon_uuid,
                    model=rec.model,
                    provider_code=rec.provider_code,
                    actual_tokens=rec.total_tokens,
                    actual_cost_micro_usd=rec.cost_micro_usd,
                )
                if applied:
                    reconciled_uncertain += 1
                else:
                    duplicate_ignored += 1
                continue

            internal_cost = internal_map.get(rec.request_id)
            if internal_cost is None:
                missing_internal += 1
                mismatches.append(
                    BillingMismatchItem(
                        request_id=rec.request_id,
                        provider_code=rec.provider_code,
                        model=rec.model,
                        internal_cost_micro_usd=None,
                        external_cost_micro_usd=rec.cost_micro_usd,
                        delta_micro_usd=None,
                        reason="missing_internal_record",
                    )
                )
                continue

            delta = rec.cost_micro_usd - internal_cost
            if abs(delta) <= tolerance_micro_usd:
                matched += 1
            else:
                mismatched += 1
                mismatches.append(
                    BillingMismatchItem(
                        request_id=rec.request_id,
                        provider_code=rec.provider_code,
                        model=rec.model,
                        internal_cost_micro_usd=internal_cost,
                        external_cost_micro_usd=rec.cost_micro_usd,
                        delta_micro_usd=delta,
                        reason="cost_mismatch",
                    )
                )

        self._dao.record_audit_event(
            AuditEventRecord(
                id=uuid4(),
                tenant_id=tenant_id,
                actor_id="billing-reconciler",
                action="billing.external_reconciled",
                resource_type="billing_reconciliation",
                resource_id=tenant_id,
                before_state=None,
                after_state={
                    "total_records": len(records),
                    "reconciled_uncertain": reconciled_uncertain,
                    "matched": matched,
                    "mismatched": mismatched,
                    "missing_internal": missing_internal,
                    "aggregate_variances": aggregate_variances,
                    "duplicate_ignored": duplicate_ignored,
                },
                request_id=get_current_request_id() or f"recon-{tenant_id}",
                created_at=datetime.now(UTC),
            )
        )
        return ReconciliationSummary(
            total_records=len(records),
            reconciled_uncertain=reconciled_uncertain,
            matched=matched,
            mismatched=mismatched,
            missing_internal=missing_internal,
            aggregate_variances=aggregate_variances,
            duplicate_ignored=duplicate_ignored,
            mismatches=tuple(mismatches),
        )
