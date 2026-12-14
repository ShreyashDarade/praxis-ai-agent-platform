"""Liveness and /metrics must not depend on any backing service."""
from fastapi import FastAPI
from fastapi.testclient import TestClient

from praxis.api.routes import health
from praxis.observability.metrics import metrics


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(health.router)
    return TestClient(app)


def test_livez_answers_without_touching_any_dependency():
    response = _client().get("/livez")

    assert response.status_code == 200
    assert response.json() == {"status": "alive"}


def test_metrics_serves_prometheus_text():
    metrics.increment("praxis.test.probe_hits")

    response = _client().get("/metrics")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert "praxis_test_probe_hits" in response.text
