"""Smoke test for the /healthz liveness route."""
from fastapi.testclient import TestClient

from app.main import app


def test_healthz() -> None:
    client = TestClient(app)
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_root() -> None:
    client = TestClient(app)
    response = client.get("/")
    assert response.status_code == 200
    assert response.json() == {
        "service": "Twiggy Genie API",
        "status": "ok",
        "docs": "/docs",
    }
    assert "/" not in app.openapi()["paths"]
