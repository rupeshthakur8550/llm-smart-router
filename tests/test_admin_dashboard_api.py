from __future__ import annotations

from fastapi.testclient import TestClient

from llm_playground.config import get_settings
from llm_playground.main import app


def test_admin_dashboard_analytics_endpoints(monkeypatch) -> None:
    monkeypatch.setenv("MANAGEMENT_API_KEY", "test-admin-key")
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        headers = {"X-Admin-Key": "test-admin-key"}

        ov = client.get("/api/v1/admin/overview?window_hours=24", headers=headers)
        assert ov.status_code == 200, ov.text
        ov_body = ov.json()
        assert "kpis" in ov_body
        assert "tier_breakdown" in ov_body
        assert "langfuse" in ov_body

        callers = client.get("/api/v1/admin/callers", headers=headers)
        assert callers.status_code == 200
        assert "callers" in callers.json()

        traces = client.get("/api/v1/admin/traces?limit=20", headers=headers)
        assert traces.status_code == 200
        assert "traces" in traces.json()

        missing_trace = client.get("/api/v1/admin/traces/nonexistent-trace-id", headers=headers)
        assert missing_trace.status_code == 404

        sim = client.post(
            "/api/v1/admin/routing/simulate",
            headers=headers,
            json={"prompt": "Write a Python function to parse JSON logs."},
        )
        assert sim.status_code == 200
        sim_body = sim.json()
        assert sim_body["intent"]["tier"] in {"code", "balanced", "economy", "reasoning"}

        billing = client.get("/api/v1/admin/billing/reconciliation", headers=headers)
        assert billing.status_code == 200
        assert "summary" in billing.json()
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_dashboard_static_route_serves_html() -> None:
    client = TestClient(app)
    resp = client.get("/dashboard/")
    assert resp.status_code == 200
    assert "LLM-Bifröst" in resp.text
