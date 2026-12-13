from uuid import UUID

from fastapi import APIRouter, status

from llm_playground.helpers.auth import require_management_permission, tenant_scope
from llm_playground.routers.deps import ConnectionServiceDep, ManagementPrincipalDep
from llm_playground.schemas.connections import (
    ConnectionCreateRequest,
    ConnectionOut,
    ConnectionUpdateRequest,
    ConnectionValidateRequest,
    ConnectionValidateResponse,
)
from llm_playground.schemas.models import (
    ModelOut,
    ModelSyncResponse,
    ModelTestRequest,
    ModelTestResponse,
)

router = APIRouter(prefix="/api/v1/connections", tags=["Connections"])


@router.post("/validate", response_model=ConnectionValidateResponse)
async def validate_connection(
    payload: ConnectionValidateRequest,
    service: ConnectionServiceDep,
    principal: ManagementPrincipalDep,
) -> ConnectionValidateResponse:
    """Validate unsaved provider credentials and base URL."""
    require_management_permission(principal, "connections.write")
    return await service.validate_credentials(payload)


@router.post("", response_model=ConnectionOut, status_code=status.HTTP_201_CREATED)
async def create_connection(
    payload: ConnectionCreateRequest,
    service: ConnectionServiceDep,
    principal: ManagementPrincipalDep,
) -> ConnectionOut:
    """Save a new provider connection (API key encrypted at rest)."""
    require_management_permission(principal, "connections.write")
    return await service.create_connection(payload, tenant_id=principal.tenant_id)


@router.get("", response_model=list[ConnectionOut])
async def list_connections(
    service: ConnectionServiceDep,
    principal: ManagementPrincipalDep,
) -> list[ConnectionOut]:
    """List saved provider connections with masked API keys."""
    require_management_permission(principal, "connections.read")
    return service.list_connections(tenant_id=tenant_scope(principal))


@router.get("/{connection_id}", response_model=ConnectionOut)
async def get_connection(
    connection_id: UUID,
    service: ConnectionServiceDep,
    principal: ManagementPrincipalDep,
) -> ConnectionOut:
    """Get details for a single saved connection."""
    require_management_permission(principal, "connections.read")
    return service.get_connection(connection_id, tenant_id=tenant_scope(principal))


@router.patch("/{connection_id}", response_model=ConnectionOut)
async def update_connection(
    connection_id: UUID,
    payload: ConnectionUpdateRequest,
    service: ConnectionServiceDep,
    principal: ManagementPrincipalDep,
) -> ConnectionOut:
    """Update connection name, base URL, API key, or additional config."""
    require_management_permission(principal, "connections.write")
    return service.update_connection(connection_id, payload, tenant_id=tenant_scope(principal))


@router.delete("/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_connection(
    connection_id: UUID,
    service: ConnectionServiceDep,
    principal: ManagementPrincipalDep,
) -> None:
    """Delete a saved connection and its discovered models."""
    require_management_permission(principal, "connections.write")
    service.delete_connection(connection_id, tenant_id=tenant_scope(principal))


@router.post("/{connection_id}/sync", response_model=ModelSyncResponse)
async def sync_connection_models(
    connection_id: UUID,
    service: ConnectionServiceDep,
    principal: ManagementPrincipalDep,
) -> ModelSyncResponse:
    """Discover and refresh available models for a connection."""
    require_management_permission(principal, "connections.write")
    return await service.sync_models(connection_id, tenant_id=tenant_scope(principal))


@router.get("/{connection_id}/models", response_model=list[ModelOut])
async def list_connection_models(
    connection_id: UUID,
    service: ConnectionServiceDep,
    principal: ManagementPrincipalDep,
) -> list[ModelOut]:
    """List discovered models for a specific connection."""
    require_management_permission(principal, "connections.read")
    return service.list_connection_models(connection_id, tenant_id=tenant_scope(principal))


@router.post("/{connection_id}/models/test", response_model=ModelTestResponse)
async def test_connection_model(
    connection_id: UUID,
    payload: ModelTestRequest,
    service: ConnectionServiceDep,
    principal: ManagementPrincipalDep,
) -> ModelTestResponse:
    """Execute a minimal inference probe to verify actual access for a model."""
    require_management_permission(principal, "connections.write")
    return await service.test_model_access(
        connection_id, payload.model_id, tenant_id=tenant_scope(principal)
    )
