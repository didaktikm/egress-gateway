from fastapi.testclient import TestClient

from egress_ui.app import app


def test_healthz_returns_ok():
    client = TestClient(app)
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_api_docs_are_disabled():
    client = TestClient(app)
    assert client.get("/docs").status_code == 404
