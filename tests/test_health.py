from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from llm_playground.config import Settings, get_settings
from llm_playground.main import app

client = TestClient(app)


def test_health_check() -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.headers.get("X-Request-ID", "").startswith("req_")
    data = response.json()
    assert data["status"] == "ok"
    assert "version" in data
    assert isinstance(data["llm_configured"], bool)


def test_settings_loads_workspace_env() -> None:
    settings = get_settings()
    assert settings.openai_api_key
    assert settings.openai_base_url == "https://api.ai.kodekloud.com/v1"


def test_production_mode_rejects_insecure_defaults() -> None:
    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None, environment="production")
    message = str(error.value)
    assert "REQUIRE_VIRTUAL_KEY=true" in message
    assert "MANAGEMENT_API_KEY" in message
    assert "ENCRYPTION_KEY" in message
    assert "TRUST_USER_ID_HEADER=false" in message
    assert "ALLOW_PRIVATE_BASE_URLS=false" in message
    assert "DATABASE_URL (PostgreSQL)" in message
    assert "REDIS_URL" in message


def test_production_mode_accepts_required_security_settings() -> None:
    settings = Settings(
        _env_file=None,
        environment="production",
        require_virtual_key=True,
        management_api_key="management-test-key",
        encryption_key="encryption-test-key",
        key_hash_pepper="production-test-pepper",
        trust_user_id_header=False,
        allow_private_base_urls=False,
        database_url="postgresql+psycopg://localhost/llmp",
        redis_url="redis://localhost:6379/0",
    )
    assert settings.environment == "production"


def test_production_rejects_sqlite_database_url() -> None:
    with pytest.raises(ValidationError, match="DATABASE_URL \\(PostgreSQL\\)"):
        Settings(
            _env_file=None,
            environment="production",
            require_virtual_key=True,
            management_api_key="management-test-key",
            encryption_key="encryption-test-key",
            key_hash_pepper="production-test-pepper",
            trust_user_id_header=False,
            allow_private_base_urls=False,
            database_url="sqlite:///local.db",
            redis_url="redis://localhost:6379/0",
        )


def test_production_pool_budget_checks_actual_server_capacity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import llm_playground.main as main

    settings = Settings(
        _env_file=None,
        environment="production",
        require_virtual_key=True,
        management_api_key="management-test-key",
        encryption_key="encryption-test-key",
        key_hash_pepper="production-test-pepper",
        trust_user_id_header=False,
        allow_private_base_urls=False,
        database_url="postgresql+psycopg://localhost/llmp",
        redis_url="redis://localhost:6379/0",
        pg_pool_size=8,
        pg_max_overflow=0,
        gateway_workers=4,
        gateway_replicas=2,
        pg_headroom_connections=20,
    )
    db = MagicMock()
    db.verify_schema_revision.return_value = (True, "0002_p3_benchmarks")
    db.max_connections.return_value = 80
    monkeypatch.setattr(main, "settings", settings)
    monkeypatch.setattr(main, "get_postgres_database", lambda: db)
    with pytest.raises(RuntimeError, match="pool budget exceeds"):
        main._validate_startup_schema()
    db.max_connections.return_value = 100
    main._validate_startup_schema()


def test_tenant_management_key_cannot_equal_platform_key() -> None:
    with pytest.raises(ValidationError, match="must differ from the platform key"):
        Settings(
            _env_file=None,
            management_api_key="same-secret",
            tenant_management_keys={"acme": "same-secret"},
        )
