from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

ModelAccessStatus = Literal[
    "DISCOVERED",
    "VERIFIED",
    "ACCESS_DENIED",
    "QUOTA_EXCEEDED",
    "RATE_LIMITED",
    "UNAVAILABLE",
    "UNVERIFIED",
]


class ModelOut(BaseModel):
    id: UUID
    connection_id: UUID
    provider_code: str
    model_id: str
    display_name: str
    model_type: str
    context_window: int | None
    capabilities: dict[str, bool]
    access_status: ModelAccessStatus
    is_enabled: bool
    metadata: dict[str, object]
    last_synced_at: datetime


class ModelSyncResponse(BaseModel):
    connection_id: UUID
    total_models: int
    models: list[ModelOut]


class ModelTestRequest(BaseModel):
    model_id: str = Field(..., min_length=1, max_length=256)


class ModelTestResponse(BaseModel):
    connection_id: UUID
    model_id: str
    access_status: ModelAccessStatus
    detail: str | None = None


class ProviderSummaryItem(BaseModel):
    provider: str
    connection_status: str
    discovered_models: int
    verified_models: int


class ModelsSummaryResponse(BaseModel):
    total_connections: int
    active_connections: int
    total_discovered_models: int
    total_verified_models: int
    total_unverified_models: int
    providers: list[ProviderSummaryItem]
