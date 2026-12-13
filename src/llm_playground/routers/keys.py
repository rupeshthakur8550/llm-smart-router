from uuid import UUID

from fastapi import APIRouter, Query, status

from llm_playground.helpers.auth import (
    require_management_permission,
    require_tenant_access,
    tenant_scope,
)
from llm_playground.routers.deps import GovernanceServiceDep, ManagementPrincipalDep
from llm_playground.schemas.keys import (
    RevocationRequestCreate,
    RevocationRequestOut,
    RevocationReviewRequest,
    UsageSummaryResponse,
    VirtualKeyCreateRequest,
    VirtualKeyCreateResponse,
    VirtualKeyOut,
    VirtualKeyRotateRequest,
    VirtualKeyRotateResponse,
)

router = APIRouter(prefix="/api/v1/keys", tags=["Virtual Keys & Governance"])


@router.post("", response_model=VirtualKeyCreateResponse, status_code=status.HTTP_201_CREATED)
def create_virtual_key(
    payload: VirtualKeyCreateRequest,
    service: GovernanceServiceDep,
    principal: ManagementPrincipalDep,
) -> VirtualKeyCreateResponse:
    """Issue a new virtual API key with hard budgets, rate limits, and model allowlists."""
    require_management_permission(principal, "keys.write")
    require_tenant_access(principal, payload.tenant_id)
    return service.create_key(payload, actor_id=principal.user_id)


@router.get("", response_model=list[VirtualKeyOut])
def list_virtual_keys(
    service: GovernanceServiceDep,
    principal: ManagementPrincipalDep,
) -> list[VirtualKeyOut]:
    """List issued virtual API keys (masked prefixes only)."""
    require_management_permission(principal, "keys.read")
    return service.list_keys(tenant_id=tenant_scope(principal))


@router.get("/revoke-requests", response_model=list[RevocationRequestOut])
def list_revocation_requests(
    service: GovernanceServiceDep,
    principal: ManagementPrincipalDep,
    request_status: str | None = Query(
        default=None,
        alias="status",
        description="Filter by status: pending, approved, or rejected",
    ),
) -> list[RevocationRequestOut]:
    """Admin endpoint to list virtual key revocation requests."""
    require_management_permission(principal, "keys.read")
    return service.list_revocation_requests(
        status=request_status, tenant_id=tenant_scope(principal)
    )


@router.post("/revoke-requests/{request_id}/review", response_model=RevocationRequestOut)
def review_revocation_request(
    request_id: UUID,
    payload: RevocationReviewRequest,
    service: GovernanceServiceDep,
    principal: ManagementPrincipalDep,
) -> RevocationRequestOut:
    """Admin review: approve (revokes key) or reject a revocation request."""
    require_management_permission(principal, "keys.write")
    return service.review_revocation_request(
        request_id, payload, tenant_id=tenant_scope(principal), actor_id=principal.user_id
    )


@router.get("/{key_id}", response_model=VirtualKeyOut)
def get_virtual_key(
    key_id: UUID,
    service: GovernanceServiceDep,
    principal: ManagementPrincipalDep,
) -> VirtualKeyOut:
    """Get details and current usage for a virtual API key."""
    require_management_permission(principal, "keys.read")
    return service.get_key(key_id, tenant_id=tenant_scope(principal))


@router.get("/{key_id}/usage", response_model=UsageSummaryResponse)
def get_virtual_key_usage(
    key_id: UUID,
    service: GovernanceServiceDep,
    principal: ManagementPrincipalDep,
) -> UsageSummaryResponse:
    """Get token, cost, and per-user usage breakdown for a virtual API key."""
    require_management_permission(principal, "keys.read")
    return service.get_usage_summary(key_id, tenant_id=tenant_scope(principal))


@router.post("/{key_id}/rotate", response_model=VirtualKeyRotateResponse)
def rotate_virtual_key(
    key_id: UUID,
    service: GovernanceServiceDep,
    principal: ManagementPrincipalDep,
    payload: VirtualKeyRotateRequest | None = None,
) -> VirtualKeyRotateResponse:
    """Rotate a virtual API key (immediate or graceful with grace_seconds)."""
    grace = payload.grace_seconds if payload else 0
    require_management_permission(principal, "keys.write")
    return service.rotate_key(
        key_id,
        grace_seconds=grace,
        actor_id=principal.user_id,
        tenant_id=tenant_scope(principal),
    )


@router.post("/{key_id}/revoke", response_model=VirtualKeyOut)
def revoke_virtual_key_immediately(
    key_id: UUID,
    service: GovernanceServiceDep,
    principal: ManagementPrincipalDep,
) -> VirtualKeyOut:
    """Immediate kill-switch for compromised keys by an authorized admin/owner."""
    require_management_permission(principal, "keys.write")
    return service.revoke_key_immediately(
        key_id, actor_id=principal.user_id, tenant_id=tenant_scope(principal)
    )


@router.post("/{key_id}/reset-usage", response_model=VirtualKeyOut)
def reset_virtual_key_usage(
    key_id: UUID,
    service: GovernanceServiceDep,
    principal: ManagementPrincipalDep,
) -> VirtualKeyOut:
    """Admin reset of consumed tokens/cost after a key's budget ran out."""
    require_management_permission(principal, "keys.write")
    return service.reset_usage(
        key_id, actor_id=principal.user_id, tenant_id=tenant_scope(principal)
    )


@router.post(
    "/{key_id}/revoke-requests",
    response_model=RevocationRequestOut,
    status_code=status.HTTP_201_CREATED,
)
def submit_revocation_request(
    key_id: UUID,
    payload: RevocationRequestCreate,
    service: GovernanceServiceDep,
    principal: ManagementPrincipalDep,
) -> RevocationRequestOut:
    """Submit a revocation request with a reason for admin review."""
    require_management_permission(principal, "keys.write")
    return service.submit_revocation_request(key_id, payload, tenant_id=tenant_scope(principal))
