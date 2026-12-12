"""Basic health tests for the CloseLoop backend stub."""

from fastapi.testclient import TestClient

from backend.main import app


def test_backend_health() -> None:
    client = TestClient(app)
    response = client.get("/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["service"] == "CloseLoop"
