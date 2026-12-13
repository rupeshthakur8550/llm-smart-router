from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field


class TenantCreateRequest(BaseModel):
    id: str = Field(..., min_length=2, max_length=64, pattern=r"^[a-z0-9_-]+$")
    name: str = Field(..., min_length=1, max_length=128)


class TenantOut(BaseModel):
    id: str
    name: str
    is_active: bool
    created_at: datetime


class ProjectCreateRequest(BaseModel):
    id: str = Field(..., min_length=2, max_length=64, pattern=r"^[a-z0-9_-]+$")
    name: str = Field(..., min_length=1, max_length=128)


class ProjectOut(BaseModel):
    id: str
    tenant_id: str
    name: str
    is_active: bool
    created_at: datetime


class AuditEventOut(BaseModel):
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
