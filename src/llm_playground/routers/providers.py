from fastapi import APIRouter, Query

from llm_playground.api.registry import list_providers
from llm_playground.helpers.auth import require_management_permission
from llm_playground.routers.deps import ManagementPrincipalDep
from llm_playground.schemas.providers import ProviderListResponse, ProviderOut

router = APIRouter(prefix="/api/v1/providers", tags=["Providers"])


@router.get("", response_model=ProviderListResponse)
async def get_providers(
    principal: ManagementPrincipalDep,
    category: str | None = Query(
        default=None,
        description="Filter by category: cloud, enterprise, or self_hosted",
    ),
) -> ProviderListResponse:
    """List all supported LLM providers from the master registry."""
    require_management_permission(principal, "catalog.read")
    specs = list_providers(category=category)
    items = [
        ProviderOut(
            provider_code=p.provider_code,
            name=p.name,
            category=p.category,
            adapter_type=p.adapter_type,
            default_base_url=p.default_base_url,
            auth_type=p.auth_type,
            discovery_strategy=p.discovery_strategy,
            config_schema=p.config_schema,
            default_models=list(p.default_models),
            is_active=p.is_active,
        )
        for p in specs
    ]
    return ProviderListResponse(total=len(items), providers=items)
