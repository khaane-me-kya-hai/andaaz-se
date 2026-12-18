from fastapi.testclient import TestClient

from app.main import app


def test_health_endpoint() -> None:
    response = TestClient(app).get("/api/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "ai_provider": "bedrock",
        "ai_model": "amazon.nova-lite-v1:0",
    }
