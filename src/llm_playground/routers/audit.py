from fastapi import APIRouter, HTTPException, Query

from llm_playground.helpers.auth import require_management_permission, tenant_scope
from llm_playground.routers.deps import DaoDep, ManagementPrincipalDep
from llm_playground.schemas.tenants import AuditEventOut

router = APIRouter(prefix="/api/v1/audit-events", tags=["Audit"])


@router.get("", response_model=list[AuditEventOut])
async def list_audit_events(
    dao: DaoDep,
    principal: ManagementPrincipalDep,
    tenant_id: str | None = Query(default=None),
) -> list[AuditEventOut]:
    """List immutable management-plane audit events."""
    require_management_permission(principal, "audit.read")
    scope = tenant_scope(principal)
    if scope is not None and tenant_id is not None and tenant_id != scope:
        raise HTTPException(status_code=404, detail="Resource not found.")
    events = dao.list_audit_events(tenant_id=scope or tenant_id)
    return [
        AuditEventOut(
            id=e.id,
            tenant_id=e.tenant_id,
            actor_id=e.actor_id,
            action=e.action,
            resource_type=e.resource_type,
            resource_id=e.resource_id,
            before_state=e.before_state,
            after_state=e.after_state,
            request_id=e.request_id,
            created_at=e.created_at,
        )
        for e in events
    ]
