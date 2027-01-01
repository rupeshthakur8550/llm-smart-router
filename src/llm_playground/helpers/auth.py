import hmac
from dataclasses import dataclass

from fastapi import Header, HTTPException

from llm_playground.config import get_settings
from llm_playground.helpers.oidc_jwt import verify_management_jwt


@dataclass(frozen=True, slots=True)
class RequestPrincipal:
    """Authenticated caller identity for management or inference planes."""

    tenant_id: str
    project_id: str
    user_id: str
    roles: tuple[str, ...] = ("developer",)


def get_management_principal(
    authorization: str | None = Header(default=None),
    x_admin_key: str | None = Header(default=None),
    x_tenant_id: str | None = Header(default=None),
    x_project_id: str | None = Header(default=None),
    x_actor_id: str | None = Header(default=None),
) -> RequestPrincipal:
    """Derive management scope from OIDC/JWT Bearer token or configured static admin key."""
    settings = get_settings()
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
        if token.startswith("llmp_"):
            raise HTTPException(
                status_code=403,
                detail="Virtual API keys cannot authenticate to management endpoints.",
            )
        claims = verify_management_jwt(token, settings=settings)
        if "platform_admin" not in claims.roles and x_tenant_id and x_tenant_id != claims.tenant_id:
            raise HTTPException(status_code=403, detail="Tenant access denied.")
        return RequestPrincipal(
            tenant_id=(
                (x_tenant_id or claims.tenant_id)
                if "platform_admin" in claims.roles
                else claims.tenant_id
            ),
            project_id=x_project_id or claims.project_id,
            user_id=claims.subject,
            roles=claims.roles,
        )

    if settings.oidc_required:
        raise HTTPException(status_code=401, detail="OIDC Bearer token is required.")

    if (
        x_admin_key
        and settings.management_api_key
        and hmac.compare_digest(x_admin_key, settings.management_api_key)
    ):
        return RequestPrincipal(
            tenant_id=x_tenant_id or "default",
            project_id=x_project_id or "default",
            user_id=x_actor_id or "platform-admin",
            roles=("platform_admin",),
        )
    if x_admin_key:
        for tenant_id, configured_key in settings.tenant_management_keys.items():
            if configured_key and hmac.compare_digest(x_admin_key, configured_key):
                if x_tenant_id and x_tenant_id != tenant_id:
                    raise HTTPException(status_code=403, detail="Tenant access denied.")
                return RequestPrincipal(
                    tenant_id=tenant_id,
                    project_id=x_project_id or "default",
                    user_id=f"tenant-admin:{tenant_id}",
                    roles=("tenant_admin",),
                )
    if settings.management_api_key or settings.tenant_management_keys:
        raise HTTPException(status_code=401, detail="Valid X-Admin-Key is required.")
    # Local development without configured management credentials.
    return RequestPrincipal(
        tenant_id=x_tenant_id or "default",
        project_id=x_project_id or "default",
        user_id=x_actor_id or "local-admin",
        roles=("platform_admin",),
    )


def is_platform_admin(principal: RequestPrincipal) -> bool:
    """Return whether a management principal can administer all tenants."""
    return "platform_admin" in principal.roles


def tenant_scope(principal: RequestPrincipal) -> str | None:
    """Return an enforced tenant filter, or None for a platform admin."""
    return None if is_platform_admin(principal) else principal.tenant_id


def require_tenant_access(principal: RequestPrincipal, tenant_id: str) -> None:
    """Reject cross-tenant management access without revealing resource existence."""
    if not is_platform_admin(principal) and principal.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="Resource not found.")


_ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "tenant_admin": frozenset(
        {
            "catalog.read",
            "connections.read",
            "connections.write",
            "keys.read",
            "keys.write",
            "audit.read",
            "tenants.read",
            "projects.write",
        }
    ),
    "developer": frozenset({"catalog.read", "connections.read", "tenants.read"}),
    "auditor": frozenset({"catalog.read", "keys.read", "audit.read", "tenants.read"}),
}


def require_management_permission(principal: RequestPrincipal, permission: str) -> None:
    """Enforce one management-plane permission from the authenticated role."""
    if is_platform_admin(principal):
        return
    if not any(permission in _ROLE_PERMISSIONS.get(role, ()) for role in principal.roles):
        raise HTTPException(status_code=403, detail="Management permission denied.")
