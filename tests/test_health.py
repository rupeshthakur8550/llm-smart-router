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
    )
    assert settings.environment == "production"


def test_tenant_management_key_cannot_equal_platform_key() -> None:
    with pytest.raises(ValidationError, match="must differ from the platform key"):
        Settings(
            _env_file=None,
            management_api_key="same-secret",
            tenant_management_keys={"acme": "same-secret"},
        )
