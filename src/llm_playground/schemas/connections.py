from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field


class ConnectionValidateRequest(BaseModel):
    provider_code: str = Field(..., min_length=1, max_length=64)
    base_url: str | None = Field(default=None, max_length=512)
    api_key: str | None = Field(default=None, max_length=512)
    additional_config: dict[str, object] = Field(default_factory=dict)


class ConnectionValidateResponse(BaseModel):
    valid: bool
    provider_code: str
    resolved_base_url: str | None
    message: str


class ConnectionCreateRequest(BaseModel):
    provider_code: str = Field(..., min_length=1, max_length=64)
    connection_name: str = Field(..., min_length=1, max_length=128)
    base_url: str | None = Field(default=None, max_length=512)
    api_key: str | None = Field(default=None, max_length=512)
    additional_config: dict[str, object] = Field(default_factory=dict)
    auto_discover: bool = True


class ConnectionUpdateRequest(BaseModel):
    connection_name: str | None = Field(default=None, min_length=1, max_length=128)
    base_url: str | None = Field(default=None, max_length=512)
    api_key: str | None = Field(default=None, max_length=512)
    additional_config: dict[str, object] | None = None


class ConnectionOut(BaseModel):
    id: UUID
    provider_code: str
    connection_name: str
    base_url: str | None
    masked_api_key: str
    additional_config: dict[str, object]
    connection_status: str
    last_verified_at: datetime | None
    created_at: datetime
    updated_at: datetime
