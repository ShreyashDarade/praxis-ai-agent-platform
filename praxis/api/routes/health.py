# praxis/api/routes/health.py
"""Health, liveness, readiness and metrics routes (spec section 14).

The health-check registry (`register_health_check`, `HEALTH_CHECKS`,
`run_health_checks`) lives in `praxis.api.container`; this module is only the
route surface.
"""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse, Response

from praxis.api import container
from praxis.observability import prometheus
from praxis.observability.metrics import metrics

router = APIRouter()


@router.get("/livez")
async def livez() -> dict[str, str]:
    """Liveness: the process is up and its event loop is answering.

    Deliberately touches no dependency. A liveness probe that checks the
    database turns a Postgres blip into a restart storm of healthy pods;
    dependency checks belong to `/readyz`.
    """
    return {"status": "alive"}


@router.get("/metrics")
async def prometheus_metrics() -> Response:
    """Prometheus scrape target over the in-process `MetricsRegistry`.

    Unauthenticated by convention (Prometheus scrapers carry no API key);
    expose it on the internal network only, never through the public
    ingress.
    """
    return Response(
        content=prometheus.render(metrics.snapshot()),
        media_type=prometheus.CONTENT_TYPE,
    )


@router.get("/readyz")
@router.get("/health")
async def health() -> JSONResponse:
    results = await container.run_health_checks()

    overall = all(r.healthy for r in results)
    body = {
        "healthy": overall,
        "components": [{"name": r.name, "healthy": r.healthy, "detail": r.detail} for r in results],
    }
    return JSONResponse(content=body, status_code=200 if overall else 503)
