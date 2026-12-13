from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, status

from llm_playground.dao.base import ProjectRecord, TenantRecord
from llm_playground.helpers.auth import (
    is_platform_admin,
    require_management_permission,
    require_tenant_access,
    tenant_scope,
)
from llm_playground.routers.deps import DaoDep, ManagementPrincipalDep
from llm_playground.schemas.tenants import (
    ProjectCreateRequest,
    ProjectOut,
    TenantCreateRequest,
    TenantOut,
)

router = APIRouter(prefix="/api/v1/tenants", tags=["Tenancy"])


@router.post("", response_model=TenantOut, status_code=status.HTTP_201_CREATED)
async def create_tenant(
    payload: TenantCreateRequest,
    dao: DaoDep,
    principal: ManagementPrincipalDep,
) -> TenantOut:
    """Create an organization/tenant."""
    if not is_platform_admin(principal):
        raise HTTPException(status_code=403, detail="Platform admin access required.")
    record = TenantRecord(
        id=payload.id,
        name=payload.name,
        is_active=True,
        created_at=datetime.now(UTC),
    )
    dao.create_tenant(record)
    return TenantOut(
        id=record.id,
        name=record.name,
        is_active=record.is_active,
        created_at=record.created_at,
    )


@router.get("", response_model=list[TenantOut])
async def list_tenants(dao: DaoDep, principal: ManagementPrincipalDep) -> list[TenantOut]:
    """List organizations/tenants."""
    require_management_permission(principal, "tenants.read")
    return [
        TenantOut(id=t.id, name=t.name, is_active=t.is_active, created_at=t.created_at)
        for t in dao.list_tenants(tenant_id=tenant_scope(principal))
    ]


@router.post(
    "/{tenant_id}/projects",
    response_model=ProjectOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_project(
    tenant_id: str,
    payload: ProjectCreateRequest,
    dao: DaoDep,
    principal: ManagementPrincipalDep,
) -> ProjectOut:
    """Create a project inside a tenant."""
    require_management_permission(principal, "projects.write")
    require_tenant_access(principal, tenant_id)
    record = ProjectRecord(
        id=payload.id,
        tenant_id=tenant_id,
        name=payload.name,
        is_active=True,
        created_at=datetime.now(UTC),
    )
    dao.create_project(record)
    return ProjectOut(
        id=record.id,
        tenant_id=record.tenant_id,
        name=record.name,
        is_active=record.is_active,
        created_at=record.created_at,
    )


@router.get("/{tenant_id}/projects", response_model=list[ProjectOut])
async def list_projects(
    tenant_id: str,
    dao: DaoDep,
    principal: ManagementPrincipalDep,
) -> list[ProjectOut]:
    """List projects belonging to a tenant."""
    require_management_permission(principal, "tenants.read")
    require_tenant_access(principal, tenant_id)
    return [
        ProjectOut(
            id=p.id,
            tenant_id=p.tenant_id,
            name=p.name,
            is_active=p.is_active,
            created_at=p.created_at,
        )
        for p in dao.list_projects(tenant_id)
    ]
