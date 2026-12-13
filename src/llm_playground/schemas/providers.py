from pydantic import BaseModel


class ProviderOut(BaseModel):
    """Public representation of a supported LLM provider."""

    provider_code: str
    name: str
    category: str
    adapter_type: str
    default_base_url: str | None
    auth_type: str
    discovery_strategy: str
    config_schema: dict[str, object]
    default_models: list[str]
    is_active: bool


class ProviderListResponse(BaseModel):
    total: int
    providers: list[ProviderOut]
