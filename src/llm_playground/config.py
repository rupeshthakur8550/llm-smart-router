from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]
WORKSPACE_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    """Application settings loaded from environment variables or .env files."""

    model_config = SettingsConfigDict(
        env_file=(WORKSPACE_ROOT / ".env", PROJECT_ROOT / ".env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "LLM Playground"
    app_version: str = "0.1.0"
    environment: Literal["development", "production"] = "development"
    host: str = "0.0.0.0"
    port: int = 8000

    openai_api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("OPENAI_API_KEY", "kodekloud_openai_api_key"),
    )
    openai_base_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("OPENAI_BASE_URL", "base_url"),
    )
    default_model: str = "gpt-4o-mini"

    anthropic_api_key: str | None = None
    google_api_key: str | None = None

    encryption_key: str | None = None
    key_hash_pepper: str = "dev-only-change-me-pepper"
    management_api_key: str | None = None
    tenant_management_keys: dict[str, str] = Field(default_factory=dict)
    trust_user_id_header: bool = True
    allow_private_base_urls: bool = True
    request_timeout_seconds: float = 15.0
    stream_timeout_seconds: float = 120.0
    stream_idle_timeout_seconds: float = 30.0
    model_verification_ttl_seconds: int = 86_400
    database_path: str = str(PROJECT_ROOT / "llm_playground.db")
    database_url: str | None = None
    pg_pool_size: int = 20
    pg_max_overflow: int = 12
    gateway_workers: int = 1
    gateway_replicas: int = 1
    pg_headroom_connections: int = 20
    pg_pool_timeout_seconds: float = 5.0
    pg_statement_timeout_ms: int = 5000
    pg_lock_timeout_ms: int = 2000
    db_thread_pool_limit: int = 32
    redis_url: str | None = None
    global_rpm_limit: int = 2000
    tenant_rpm_limit: int = 1000
    connection_rpm_limit: int = 600
    model_rpm_limit: int = 600
    require_virtual_key: bool = False

    log_level: str = "INFO"
    otel_service_name: str = "llm-playground"
    otel_exporter_otlp_endpoint: str | None = None
    langfuse_public_key: str | None = None
    langfuse_secret_key: str | None = None
    langfuse_host: str = "https://cloud.langfuse.com"
    observability_log_prompts: bool = False
    semantic_cache_enabled: bool = False
    semantic_cache_threshold: float = 0.92
    bandit_exploration_rate: float = 0.0

    # OIDC / JWT Administrative Authentication
    oidc_issuer: str = ""
    oidc_audience: str = ""
    oidc_jwks_url: str = ""
    oidc_jwks_json: str = ""
    oidc_required: bool = False

    @model_validator(mode="before")
    @classmethod
    def _strip_surrounding_env_quotes(cls, data: object) -> object:
        """Docker --env-file preserves literal quotes around values; strip matching quotes."""
        if not isinstance(data, dict):
            return data
        cleaned: dict[object, object] = {}
        for k, v in data.items():
            if isinstance(v, str) and len(v) >= 2 and v[0] == v[-1] and v[0] in ('"', "'"):
                cleaned[k] = v[1:-1]
            else:
                cleaned[k] = v
        return cleaned

    @model_validator(mode="after")
    def validate_production_settings(self) -> "Settings":
        """Reject insecure runtime defaults when production mode is selected."""
        tenant_keys = list(self.tenant_management_keys.values())
        if any(not key for key in tenant_keys) or len(set(tenant_keys)) != len(tenant_keys):
            raise ValueError("Tenant management keys must be nonempty and unique.")
        if self.management_api_key and self.management_api_key in tenant_keys:
            raise ValueError("Tenant management keys must differ from the platform key.")
        if self.environment != "production":
            return self
        missing: list[str] = []
        if not self.require_virtual_key:
            missing.append("REQUIRE_VIRTUAL_KEY=true")
        if not self.management_api_key:
            missing.append("MANAGEMENT_API_KEY")
        if not self.encryption_key:
            missing.append("ENCRYPTION_KEY")
        if self.key_hash_pepper == "dev-only-change-me-pepper":
            missing.append("KEY_HASH_PEPPER")
        if self.trust_user_id_header:
            missing.append("TRUST_USER_ID_HEADER=false")
        if self.allow_private_base_urls:
            missing.append("ALLOW_PRIVATE_BASE_URLS=false")
        if not self.database_url or not self.database_url.startswith(
            ("postgresql://", "postgresql+psycopg://", "postgres://")
        ):
            missing.append("DATABASE_URL (PostgreSQL)")
        if not self.redis_url:
            missing.append("REDIS_URL")
        if (
            self.pg_pool_size < 1
            or self.pg_max_overflow < 0
            or self.gateway_workers < 1
            or self.gateway_replicas < 1
            or self.pg_headroom_connections < 1
        ):
            missing.append("positive PostgreSQL pool and deployment connection settings")
        if missing:
            raise ValueError("Production configuration requires: " + ", ".join(missing))
        return self


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
