import pytest
from fastapi.testclient import TestClient

from llm_playground.config import Settings
from llm_playground.main import app

client = TestClient(app)


def test_list_all_29_providers() -> None:
    response = client.get("/api/v1/providers")
    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 29
    assert len(data["providers"]) == 29

    codes = {p["provider_code"] for p in data["providers"]}
    assert {"openai", "gemini", "anthropic", "azure_openai", "ollama", "custom_openai"} <= codes


def test_filter_providers_by_category() -> None:
    cloud = client.get("/api/v1/providers?category=cloud").json()
    enterprise = client.get("/api/v1/providers?category=enterprise").json()
    self_hosted = client.get("/api/v1/providers?category=self_hosted").json()

    assert cloud["total"] == 20
    assert enterprise["total"] == 3
    assert self_hosted["total"] == 6


def test_management_key_guards_provider_connection_and_model_routes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(_env_file=None, management_api_key="test-admin-key")
    monkeypatch.setattr("llm_playground.helpers.auth.get_settings", lambda: settings)
    for path in ("/api/v1/providers", "/api/v1/connections", "/api/v1/models"):
        denied = client.get(path)
        assert denied.status_code == 401, path
    allowed = client.get("/api/v1/providers", headers={"X-Admin-Key": "test-admin-key"})
    assert allowed.status_code == 200
