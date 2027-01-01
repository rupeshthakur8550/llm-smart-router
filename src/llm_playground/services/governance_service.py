import math
import re
from collections import defaultdict
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from fastapi import HTTPException

from llm_playground.dao.base import (
    AuditEventRecord,
    ConnectionDAO,
    RevocationRequestRecord,
    UsageLogRecord,
    VirtualKeyRecord,
)
from llm_playground.helpers.pricing import (
    PRICE_VERSION,
    calculate_cost_micro_usd,
    get_model_price,
    has_known_pricing,
)
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.helpers.security import generate_virtual_key, hash_virtual_key
from llm_playground.middleware.request_id import get_current_request_id
from llm_playground.schemas.keys import (
    RevocationRequestCreate,
    RevocationRequestOut,
    RevocationReviewRequest,
    UsageSummaryResponse,
    UserUsageItem,
    VirtualKeyCreateRequest,
    VirtualKeyCreateResponse,
    VirtualKeyOut,
    VirtualKeyRotateResponse,
)

# Exact integer micro-USD ($1.00 = 1,000,000 micro-USD)
_MICRO_USD_PER_USD = 1_000_000
# Conservative fallback rate: 2,000 micro-USD ($0.002) per 1K tokens -> 2 micro-USD per token.
_MICRO_USD_PER_TOKEN = 2


def _budget_exhausted(kind: str) -> HTTPException:
    return HTTPException(
        status_code=429,
        detail=(
            f"Virtual key {kind} budget is used up. Your last request was allowed to finish; "
            "new requests are blocked. Contact your administrator to reset usage."
        ),
    )


_SECRET_FIELD_TOKENS = frozenset(
    {"key", "secret", "token", "password", "auth", "authorization", "cookie", "credential"}
)


def _is_secret_key(field_name: str) -> bool:
    parts = re.split(r"[^a-z0-9]+", field_name.lower())
    return any(part in _SECRET_FIELD_TOKENS for part in parts if part)


def _redact_value(value: object) -> object:
    if isinstance(value, dict):
        return {
            k: "[REDACTED]" if _is_secret_key(str(k)) else _redact_value(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    return value


def _redact_audit_dict(data: dict[str, object] | None) -> dict[str, object] | None:
    if data is None:
        return None
    result = _redact_value(data)
    return result if isinstance(result, dict) else None


def estimate_max_cost_micro_usd(
    *,
    model: str,
    input_tokens: int,
    max_output_tokens: int | None,
) -> int:
    """Estimate conservative upper-bound request cost in micro-USD for a resolved model."""
    price = get_model_price(model)
    out_est = max_output_tokens if max_output_tokens is not None else 512
    in_cost = (input_tokens * price.input_micro_per_million) // 1_000_000
    out_cost = (out_est * price.output_micro_per_million) // 1_000_000
    return max(1, in_cost + out_cost)


def _usd_to_micro(amount: float | None) -> int | None:
    if amount is None:
        return None
    return round(amount * _MICRO_USD_PER_USD)


def _micro_to_usd(micro: int | None) -> float | None:
    if micro is None:
        return None
    return round(micro / _MICRO_USD_PER_USD, 6)


def _to_revocation_out(record: RevocationRequestRecord) -> RevocationRequestOut:
    return RevocationRequestOut(
        id=record.id,
        virtual_key_id=record.virtual_key_id,
        requested_by=record.requested_by,
        reason=record.reason,
        status=record.status,  # type: ignore[arg-type]
        reviewed_by=record.reviewed_by,
        review_notes=record.review_notes,
        created_at=record.created_at,
        reviewed_at=record.reviewed_at,
    )


def _to_key_out(record: VirtualKeyRecord) -> VirtualKeyOut:
    return VirtualKeyOut(
        id=record.id,
        tenant_id=record.tenant_id,
        project_id=record.project_id,
        owner_user_id=record.owner_user_id,
        name=record.name,
        key_prefix=record.key_prefix,
        allowed_models=record.allowed_models,
        allowed_providers=record.allowed_providers,
        max_tokens_budget=record.max_tokens_budget,
        tokens_used=record.tokens_used,
        max_cost_usd=_micro_to_usd(record.max_cost_micro_usd),
        cost_used_usd=_micro_to_usd(record.cost_used_micro_usd) or 0.0,
        reserved_cost_usd=_micro_to_usd(record.reserved_cost_micro_usd) or 0.0,
        rpm_limit=record.rpm_limit,
        tpm_limit=record.tpm_limit,
        burst_capacity=record.burst_capacity,
        max_concurrent_requests=record.max_concurrent_requests,
        max_input_tokens=record.max_input_tokens,
        max_output_tokens=record.max_output_tokens,
        per_user_rpm_limit=record.per_user_rpm_limit,
        per_user_token_budget=record.per_user_token_budget,
        prompt_policy=record.prompt_policy,  # type: ignore[arg-type]
        is_active=record.is_active,
        expires_at=record.expires_at,
        revoked_at=record.revoked_at,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


class GovernanceService:
    """Manages virtual API keys, atomic micro-USD reservations, rate limits, and audit logs."""

    def __init__(
        self,
        *,
        dao: ConnectionDAO,
        limiter: TokenBucketLimiter,
        key_pepper: str = "",
    ) -> None:
        self._dao = dao
        self._limiter = limiter
        self._pepper = key_pepper

    def _audit(
        self,
        *,
        tenant_id: str,
        actor_id: str,
        action: str,
        resource_type: str,
        resource_id: str,
        before_state: dict[str, object] | None = None,
        after_state: dict[str, object] | None = None,
    ) -> None:
        self._dao.record_audit_event(
            AuditEventRecord(
                id=uuid4(),
                tenant_id=tenant_id,
                actor_id=actor_id,
                action=action,
                resource_type=resource_type,
                resource_id=resource_id,
                before_state=_redact_audit_dict(before_state),
                after_state=_redact_audit_dict(after_state),
                request_id=get_current_request_id(),
                created_at=datetime.now(UTC),
            )
        )

    def create_key(
        self,
        payload: VirtualKeyCreateRequest,
        *,
        actor_id: str = "local-admin",
    ) -> VirtualKeyCreateResponse:
        raw_key, key_prefix, key_hash = generate_virtual_key(pepper=self._pepper)
        now = datetime.now(UTC)
        record = VirtualKeyRecord(
            id=uuid4(),
            tenant_id=payload.tenant_id,
            project_id=payload.project_id,
            owner_user_id=payload.owner_user_id,
            name=payload.name,
            key_prefix=key_prefix,
            key_hash=key_hash,
            allowed_models=payload.allowed_models,
            allowed_providers=payload.allowed_providers,
            max_tokens_budget=payload.max_tokens_budget,
            tokens_used=0,
            max_cost_micro_usd=_usd_to_micro(payload.max_cost_usd),
            cost_used_micro_usd=0,
            reserved_cost_micro_usd=0,
            rpm_limit=payload.rpm_limit,
            tpm_limit=payload.tpm_limit,
            burst_capacity=payload.burst_capacity,
            max_concurrent_requests=payload.max_concurrent_requests,
            max_input_tokens=payload.max_input_tokens,
            max_output_tokens=payload.max_output_tokens,
            per_user_rpm_limit=payload.per_user_rpm_limit,
            per_user_token_budget=payload.per_user_token_budget,
            prompt_policy=payload.prompt_policy,
            is_active=True,
            expires_at=payload.expires_at,
            revoked_at=None,
            created_at=now,
            updated_at=now,
        )
        self._dao.create_virtual_key(record)
        self._audit(
            tenant_id=record.tenant_id,
            actor_id=actor_id,
            action="virtual_key.created",
            resource_type="virtual_key",
            resource_id=str(record.id),
            after_state={"name": record.name, "project_id": record.project_id},
        )
        return VirtualKeyCreateResponse(**_to_key_out(record).model_dump(), api_key=raw_key)

    def list_keys(self, *, tenant_id: str | None = None) -> list[VirtualKeyOut]:
        return [_to_key_out(k) for k in self._dao.list_virtual_keys(tenant_id=tenant_id)]

    def get_key(self, key_id: UUID, *, tenant_id: str | None = None) -> VirtualKeyOut:
        return _to_key_out(self._require_key(key_id, tenant_id=tenant_id))

    def rotate_key(
        self,
        key_id: UUID,
        *,
        grace_seconds: int = 0,
        actor_id: str = "local-admin",
        tenant_id: str | None = None,
    ) -> VirtualKeyRotateResponse:
        record = self._require_key(key_id, tenant_id=tenant_id)
        if not record.is_active or record.revoked_at is not None:
            raise HTTPException(status_code=400, detail="Cannot rotate a revoked virtual key.")

        now = datetime.now(UTC)
        old_prefix = record.key_prefix
        if grace_seconds > 0:
            record.previous_key_hash = record.key_hash
            record.previous_key_expires_at = now + timedelta(seconds=grace_seconds)
        else:
            record.previous_key_hash = None
            record.previous_key_expires_at = None

        raw_key, key_prefix, key_hash = generate_virtual_key(pepper=self._pepper)
        record.key_prefix = key_prefix
        record.key_hash = key_hash
        record.updated_at = now
        if not self._dao.update_virtual_key(record, tenant_id=tenant_id):
            raise HTTPException(status_code=404, detail="Virtual key not found.")
        self._audit(
            tenant_id=record.tenant_id,
            actor_id=actor_id,
            action="virtual_key.rotated",
            resource_type="virtual_key",
            resource_id=str(record.id),
            before_state={"key_prefix": old_prefix},
            after_state={"key_prefix": key_prefix, "grace_seconds": grace_seconds},
        )
        return VirtualKeyRotateResponse(**_to_key_out(record).model_dump(), api_key=raw_key)

    def revoke_key_immediately(
        self,
        key_id: UUID,
        *,
        actor_id: str = "local-admin",
        tenant_id: str | None = None,
    ) -> VirtualKeyOut:
        """Immediate kill-switch for compromised keys by an authorized admin/owner."""
        record = self._require_key(key_id, tenant_id=tenant_id)
        now = datetime.now(UTC)
        record.is_active = False
        record.revoked_at = now
        record.previous_key_hash = None
        record.previous_key_expires_at = None
        record.updated_at = now
        if not self._dao.update_virtual_key(record, tenant_id=tenant_id):
            raise HTTPException(status_code=404, detail="Virtual key not found.")
        self._audit(
            tenant_id=record.tenant_id,
            actor_id=actor_id,
            action="virtual_key.revoked_immediately",
            resource_type="virtual_key",
            resource_id=str(record.id),
            after_state={"is_active": False},
        )
        return _to_key_out(record)

    def submit_revocation_request(
        self,
        key_id: UUID,
        payload: RevocationRequestCreate,
        *,
        tenant_id: str | None = None,
    ) -> RevocationRequestOut:
        key = self._require_key(key_id, tenant_id=tenant_id)
        if not key.is_active or key.revoked_at is not None:
            raise HTTPException(status_code=400, detail="Virtual key is already revoked.")

        now = datetime.now(UTC)
        req = RevocationRequestRecord(
            id=uuid4(),
            virtual_key_id=key.id,
            requested_by=payload.requested_by,
            reason=payload.reason,
            status="pending",
            reviewed_by=None,
            review_notes=None,
            created_at=now,
            reviewed_at=None,
        )
        self._dao.create_revocation_request(req)
        return _to_revocation_out(req)

    def list_revocation_requests(
        self, status: str | None = None, *, tenant_id: str | None = None
    ) -> list[RevocationRequestOut]:
        return [
            _to_revocation_out(r)
            for r in self._dao.list_revocation_requests(status=status, tenant_id=tenant_id)
        ]

    def review_revocation_request(
        self,
        request_id: UUID,
        payload: RevocationReviewRequest,
        *,
        tenant_id: str | None = None,
        actor_id: str | None = None,
    ) -> RevocationRequestOut:
        req = self._dao.get_revocation_request(request_id, tenant_id=tenant_id)
        if req is None:
            raise HTTPException(status_code=404, detail="Revocation request not found.")
        if req.status != "pending":
            raise HTTPException(
                status_code=409,
                detail=f"Revocation request has already been {req.status}.",
            )

        now = datetime.now(UTC)
        key = self._require_key(req.virtual_key_id, tenant_id=tenant_id)
        reviewed = replace(
            req,
            reviewed_by=actor_id or payload.reviewed_by,
            review_notes=payload.review_notes,
            reviewed_at=now,
            status="approved" if payload.decision == "approve" else "rejected",
        )
        if payload.decision == "approve":
            key = replace(
                key,
                is_active=False,
                revoked_at=now,
                previous_key_hash=None,
                previous_key_expires_at=None,
                updated_at=now,
            )
        audit_event = AuditEventRecord(
            id=uuid4(),
            tenant_id=key.tenant_id,
            actor_id=reviewed.reviewed_by or "unknown",
            action=f"revocation_request.{reviewed.status}",
            resource_type="virtual_key",
            resource_id=str(key.id),
            before_state=None,
            after_state={"request_id": str(reviewed.id), "status": reviewed.status},
            request_id=get_current_request_id(),
            created_at=now,
        )
        if not self._dao.commit_revocation_review(reviewed, key, audit_event, tenant_id=tenant_id):
            raise HTTPException(status_code=409, detail="Revocation review is no longer pending.")
        return _to_revocation_out(reviewed)

    def get_usage_summary(
        self, key_id: UUID, *, tenant_id: str | None = None
    ) -> UsageSummaryResponse:
        record = self._require_key(key_id, tenant_id=tenant_id)
        logs = self._dao.list_usage_logs(key_id)
        by_user: dict[str, dict[str, int]] = defaultdict(
            lambda: {"requests": 0, "tokens": 0, "micro": 0}
        )
        for log in logs:
            entry = by_user[log.user_id]
            entry["requests"] += 1
            entry["tokens"] += log.total_tokens
            entry["micro"] += log.actual_cost_micro_usd

        users = [
            UserUsageItem(
                user_id=uid,
                requests=stats["requests"],
                total_tokens=stats["tokens"],
                estimated_cost_usd=_micro_to_usd(stats["micro"]) or 0.0,
            )
            for uid, stats in sorted(by_user.items())
        ]
        return UsageSummaryResponse(
            virtual_key_id=record.id,
            name=record.name,
            tokens_used=record.tokens_used,
            max_tokens_budget=record.max_tokens_budget,
            cost_used_usd=_micro_to_usd(record.cost_used_micro_usd) or 0.0,
            max_cost_usd=_micro_to_usd(record.max_cost_micro_usd),
            total_requests=len(logs),
            users=users,
        )

    def authenticate_key(self, raw_key: str) -> VirtualKeyRecord:
        """Validate virtual key signature, active status, revocation, and expiry."""
        key_hash = hash_virtual_key(raw_key, pepper=self._pepper)
        record = self._dao.get_virtual_key_by_hash(key_hash)
        if record is None or not record.is_active or record.revoked_at is not None:
            raise HTTPException(status_code=401, detail="Invalid or revoked virtual API key.")

        if record.expires_at is not None and record.expires_at <= datetime.now(UTC):
            raise HTTPException(status_code=401, detail="Virtual API key has expired.")
        get_tp = getattr(self._dao, "get_tenant_project_active", None)
        if get_tp is not None:
            t_active, p_active = get_tp(record.tenant_id, record.project_id)
            if t_active is False:
                raise HTTPException(status_code=403, detail="Tenant is deactivated.")
            if p_active is False:
                raise HTTPException(status_code=403, detail="Project is deactivated.")
        else:
            tenant = self._dao.get_tenant(record.tenant_id)
            if tenant is not None and not tenant.is_active:
                raise HTTPException(status_code=403, detail="Tenant is deactivated.")
            project = self._dao.get_project(record.project_id, tenant_id=record.tenant_id)
            if project is not None and not project.is_active:
                raise HTTPException(status_code=403, detail="Project is deactivated.")
        return record

    def authorize_resolved_request(
        self,
        *,
        record: VirtualKeyRecord,
        resolved_model: str,
        user_id: str,
        input_tokens: int = 1,
        max_output_tokens: int | None = None,
        bucket_cost: float = 1.0,
        reserve_micro_usd: int | None = None,
        reserve_tokens: int | None = None,
        request_id: str | None = None,
    ) -> tuple[UUID | None, int, int]:
        """Enforce post-route model policy, token bounds, RPM/TPM, and atomic reservation."""
        if record.allowed_models and resolved_model not in record.allowed_models:
            raise HTTPException(
                status_code=403,
                detail=f"Model '{resolved_model}' is not permitted for this virtual key.",
            )

        if record.max_input_tokens is not None and input_tokens > record.max_input_tokens:
            raise HTTPException(
                status_code=400,
                detail=f"Input tokens ({input_tokens}) exceed limit ({record.max_input_tokens}).",
            )

        if (
            record.max_output_tokens is not None
            and max_output_tokens is not None
            and max_output_tokens > record.max_output_tokens
        ):
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Requested max_tokens ({max_output_tokens}) exceeds limit "
                    f"({record.max_output_tokens})."
                ),
            )

        # Soft budgets: a request is admitted while ANY budget remains and always runs to
        # completion (it may overrun). Only the NEXT request after exhaustion is refused.
        if record.max_tokens_budget is not None and record.tokens_used >= record.max_tokens_budget:
            raise _budget_exhausted("token")
        if (
            record.max_cost_micro_usd is not None
            and record.cost_used_micro_usd >= record.max_cost_micro_usd
        ):
            raise _budget_exhausted("cost")
        if record.per_user_token_budget is not None:
            user_tokens = self._dao.get_user_tokens_used(record.id, user_id)
            if user_tokens >= record.per_user_token_budget:
                raise _budget_exhausted(f"per-user token (user '{user_id}')")

        # Reserve before rate limiting so a budget refusal never burns rate-limit tokens.
        res_id, res_micro, res_tokens = self._reserve(
            record=record,
            resolved_model=resolved_model,
            user_id=user_id,
            input_tokens=input_tokens,
            max_output_tokens=max_output_tokens,
            reserve_micro_usd=reserve_micro_usd,
            reserve_tokens=reserve_tokens,
            request_id=request_id,
        )
        try:
            self._consume_rate_limits(
                record=record,
                user_id=user_id,
                input_tokens=input_tokens,
                max_output_tokens=max_output_tokens,
                bucket_cost=bucket_cost,
            )
        except BaseException:
            self.release_reservation(
                record.id, res_micro, reserved_tokens=res_tokens, reservation_id=res_id
            )
            raise
        return res_id, res_micro, res_tokens

    def _consume_rate_limits(
        self,
        *,
        record: VirtualKeyRecord,
        user_id: str,
        input_tokens: int,
        max_output_tokens: int | None,
        bucket_cost: float,
    ) -> None:
        if record.rpm_limit is not None:
            allowed, retry_after = self._limiter.consume(
                bucket_key=f"key:{record.id}",
                rpm_limit=record.rpm_limit,
                burst_capacity=record.burst_capacity,
                cost=bucket_cost,
            )
            if not allowed:
                raise HTTPException(
                    status_code=429,
                    detail="Virtual key rate limit exceeded.",
                    headers={"Retry-After": str(math.ceil(retry_after))},
                )

        if record.tpm_limit is not None:
            estimated_tokens = input_tokens + (max_output_tokens or 256)
            allowed, retry_after = self._limiter.consume(
                bucket_key=f"key:{record.id}:tpm",
                rpm_limit=record.tpm_limit,
                burst_capacity=record.tpm_limit,
                cost=float(estimated_tokens),
            )
            if not allowed:
                raise HTTPException(
                    status_code=429,
                    detail="Virtual key tokens-per-minute (TPM) limit exceeded.",
                    headers={"Retry-After": str(math.ceil(retry_after))},
                )

        if record.per_user_rpm_limit is not None:
            allowed, retry_after = self._limiter.consume(
                bucket_key=f"key:{record.id}:user:{user_id}",
                rpm_limit=record.per_user_rpm_limit,
                burst_capacity=record.per_user_rpm_limit,
                cost=bucket_cost,
            )
            if not allowed:
                raise HTTPException(
                    status_code=429,
                    detail=f"Per-user rate limit exceeded for '{user_id}'.",
                    headers={"Retry-After": str(math.ceil(retry_after))},
                )

    def _reserve(
        self,
        *,
        record: VirtualKeyRecord,
        resolved_model: str,
        user_id: str,
        input_tokens: int,
        max_output_tokens: int | None,
        reserve_micro_usd: int | None,
        reserve_tokens: int | None,
        request_id: str | None = None,
    ) -> tuple[UUID | None, int, int]:
        res_micro = (
            reserve_micro_usd
            if reserve_micro_usd is not None
            else estimate_max_cost_micro_usd(
                model=resolved_model,
                input_tokens=input_tokens,
                max_output_tokens=max_output_tokens,
            )
        )
        if (
            record.max_cost_micro_usd is not None
            and reserve_micro_usd is None
            and not has_known_pricing(resolved_model)
        ):
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Model '{resolved_model}' has no known pricing for a USD-budgeted virtual key."
                ),
            )
        res_tokens = (
            reserve_tokens
            if reserve_tokens is not None
            else input_tokens + (max_output_tokens or 1)
        )

        res_id = self._dao.reserve_budget(
            record.id,
            res_micro,
            reserve_tokens=res_tokens,
            user_id=user_id,
            request_id=request_id or get_current_request_id(),
        )
        if res_id is None:
            # Budget has <= 10% left and another request (whoever reserved first) is
            # still running; it finishes in full and settles before anyone else may start.
            raise HTTPException(
                status_code=429,
                detail=(
                    "Only 10% or less of this key's budget is left, so only one session can "
                    "run at a time and another request is already in progress. Retry after "
                    "it finishes; if the budget is then used up, contact your administrator "
                    "to reset usage."
                ),
                headers={"Retry-After": "5"},
            )
        return res_id, res_micro, res_tokens

    def reset_usage(
        self,
        key_id: UUID,
        *,
        actor_id: str = "local-admin",
        tenant_id: str | None = None,
    ) -> VirtualKeyOut:
        """Admin reset of consumed tokens/cost (key-wide and per-user) after a budget ran out."""
        before = self._require_key(key_id, tenant_id=tenant_id)
        if not self._dao.reset_usage(key_id, tenant_id=tenant_id):
            raise HTTPException(status_code=404, detail="Virtual key not found.")
        self._audit(
            tenant_id=before.tenant_id,
            actor_id=actor_id,
            action="virtual_key.usage_reset",
            resource_type="virtual_key",
            resource_id=str(key_id),
            before_state={
                "tokens_used": before.tokens_used,
                "cost_used_micro_usd": before.cost_used_micro_usd,
            },
            after_state={"tokens_used": 0, "cost_used_micro_usd": 0},
        )
        return _to_key_out(self._require_key(key_id, tenant_id=tenant_id))

    def settle_usage(
        self,
        *,
        record: VirtualKeyRecord,
        user_id: str,
        model: str,
        provider_code: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        reserved_micro_usd: int,
        reserved_tokens: int = 0,
        reservation_id: UUID | None = None,
        status: str = "success",
    ) -> None:
        actual_micro_usd = calculate_cost_micro_usd(
            model_id=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
        log = UsageLogRecord(
            id=uuid4(),
            request_id=get_current_request_id(),
            tenant_id=record.tenant_id,
            project_id=record.project_id,
            virtual_key_id=record.id,
            user_id=user_id,
            model=model,
            provider_code=provider_code,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            reserved_cost_micro_usd=reserved_micro_usd,
            reserved_tokens=reserved_tokens,
            actual_cost_micro_usd=actual_micro_usd,
            price_version=PRICE_VERSION,
            status=status,
            created_at=datetime.now(UTC),
        )
        self._dao.settle_usage(log, reservation_id=reservation_id)

    def release_reservation(
        self,
        key_id: UUID,
        reserved_micro_usd: int,
        *,
        reserved_tokens: int = 0,
        reservation_id: UUID | None = None,
    ) -> None:
        if reservation_id is not None:
            self._dao.release_reservation(
                key_id,
                reserved_micro_usd,
                reserve_tokens=reserved_tokens,
                reservation_id=reservation_id,
            )

    def mark_reservation_in_flight(self, reservation_id: UUID | None) -> bool:
        """Mark a reservation IN_FLIGHT immediately before dispatching to an upstream provider."""
        if reservation_id is None:
            return False
        return self._dao.mark_reservation_in_flight(reservation_id)

    def mark_reservation_uncertain(self, reservation_id: UUID | None) -> bool:
        """Mark a reservation UNCERTAIN on timeout so held budget is not freed prematurely."""
        if reservation_id is None:
            return False
        return self._dao.mark_reservation_uncertain(reservation_id)

    def reconcile_verified_usage(
        self,
        reservation_id: UUID,
        *,
        reconciliation_id: UUID,
        model: str,
        provider_code: str,
        actual_tokens: int,
        actual_cost_micro_usd: int,
    ) -> bool:
        """Apply trusted provider billing evidence once; never infer it from an HTTP error."""
        return self._dao.reconcile_uncertain_usage(
            reservation_id,
            reconciliation_id=reconciliation_id,
            model=model,
            provider_code=provider_code,
            actual_tokens=actual_tokens,
            actual_cost_micro_usd=actual_cost_micro_usd,
        )

    def _require_key(self, key_id: UUID, *, tenant_id: str | None = None) -> VirtualKeyRecord:
        record = self._dao.get_virtual_key(key_id, tenant_id=tenant_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Virtual key not found.")
        return record
