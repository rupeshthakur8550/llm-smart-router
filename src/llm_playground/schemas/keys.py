from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class VirtualKeyCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    tenant_id: str = Field(default="default", min_length=1, max_length=64)
    project_id: str = Field(default="default", min_length=1, max_length=64)
    owner_user_id: str = Field(default="anonymous", min_length=1, max_length=128)
    allowed_models: list[str] = Field(default_factory=list)
    allowed_providers: list[str] = Field(default_factory=list)
    max_tokens_budget: int | None = Field(default=None, ge=1)
    max_cost_usd: float | None = Field(default=None, gt=0.0)
    rpm_limit: int | None = Field(default=None, ge=1)
    tpm_limit: int | None = Field(default=None, ge=1)
    burst_capacity: int | None = Field(default=None, ge=1)
    max_concurrent_requests: int | None = Field(default=None, ge=1)
    max_input_tokens: int | None = Field(default=None, ge=1)
    max_output_tokens: int | None = Field(default=None, ge=1)
    per_user_rpm_limit: int | None = Field(default=None, ge=1)
    per_user_token_budget: int | None = Field(default=None, ge=1)
    prompt_policy: Literal["raw", "concise", "role_concise"] = "raw"
    expires_at: datetime | None = None


class VirtualKeyRotateRequest(BaseModel):
    grace_seconds: int = Field(default=0, ge=0, le=86400)


class VirtualKeyOut(BaseModel):
    id: UUID
    tenant_id: str
    project_id: str
    owner_user_id: str
    name: str
    key_prefix: str
    allowed_models: list[str]
    allowed_providers: list[str]
    max_tokens_budget: int | None
    tokens_used: int
    max_cost_usd: float | None
    cost_used_usd: float
    reserved_cost_usd: float
    rpm_limit: int | None
    tpm_limit: int | None
    burst_capacity: int | None
    max_concurrent_requests: int | None
    max_input_tokens: int | None
    max_output_tokens: int | None
    per_user_rpm_limit: int | None
    per_user_token_budget: int | None
    prompt_policy: Literal["raw", "concise", "role_concise"]
    is_active: bool
    expires_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime
    updated_at: datetime


class VirtualKeyCreateResponse(VirtualKeyOut):
    """Returned only once on key creation; includes the plaintext virtual key."""

    api_key: str


class VirtualKeyRotateResponse(VirtualKeyOut):
    """Returned on key rotation; includes the new plaintext virtual key."""

    api_key: str


class UserUsageItem(BaseModel):
    user_id: str
    requests: int
    total_tokens: int
    estimated_cost_usd: float


class UsageSummaryResponse(BaseModel):
    virtual_key_id: UUID
    name: str
    tokens_used: int
    max_tokens_budget: int | None
    cost_used_usd: float
    max_cost_usd: float | None
    total_requests: int
    users: list[UserUsageItem]


class RevocationRequestCreate(BaseModel):
    requested_by: str = Field(default="user", min_length=1, max_length=128)
    reason: str = Field(..., min_length=5, max_length=500)


class RevocationReviewRequest(BaseModel):
    decision: Literal["approve", "reject"]
    reviewed_by: str = Field(..., min_length=1, max_length=128)
    review_notes: str | None = Field(default=None, max_length=500)


class RevocationRequestOut(BaseModel):
    id: UUID
    virtual_key_id: UUID
    requested_by: str
    reason: str
    status: Literal["pending", "approved", "rejected"]
    reviewed_by: str | None
    review_notes: str | None
    created_at: datetime
    reviewed_at: datetime | None
