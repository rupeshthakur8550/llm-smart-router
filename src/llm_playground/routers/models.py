from fastapi import APIRouter

from llm_playground.helpers.auth import require_management_permission, tenant_scope
from llm_playground.routers.deps import ConnectionServiceDep, ManagementPrincipalDep
from llm_playground.schemas.models import ModelOut, ModelsSummaryResponse

router = APIRouter(prefix="/api/v1/models", tags=["Models"])


@router.get("", response_model=list[ModelOut])
async def list_all_models(
    service: ConnectionServiceDep,
    principal: ManagementPrincipalDep,
) -> list[ModelOut]:
    """List all discovered models across saved connections."""
    require_management_permission(principal, "catalog.read")
    return service.list_all_models(tenant_id=tenant_scope(principal))


@router.get("/summary", response_model=ModelsSummaryResponse)
async def get_models_summary(
    service: ConnectionServiceDep,
    principal: ManagementPrincipalDep,
) -> ModelsSummaryResponse:
    """Return dynamic connection and model verification counts."""
    require_management_permission(principal, "catalog.read")
    return service.get_models_summary(tenant_id=tenant_scope(principal))
