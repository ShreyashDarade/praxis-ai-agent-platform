# syntax=docker/dockerfile:1
# Praxis API image. One uvicorn worker per container: scale by running
# more replicas behind a load balancer, not more workers per container
# (the orchestrator keeps in-memory state per process; see
# ARCHITECTURE.md §4).

# The web console and launch page (frontend/), built to praxis/web/.
FROM node:22-slim AS web
WORKDIR /web/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN mkdir -p ../praxis/web && npm run build

FROM python:3.11-slim AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
WORKDIR /build
# CPU-only torch: sentence-transformers pulls torch transitively and the
# default wheel bundles CUDA (~2 GB) that an API container never uses.
RUN pip install torch --index-url https://download.pytorch.org/whl/cpu
COPY pyproject.toml ./
COPY praxis ./praxis
COPY --from=web /web/praxis/web/console ./praxis/web/console
COPY --from=web /web/praxis/web/site ./praxis/web/site
RUN pip install ".[otlp]"

FROM python:3.11-slim AS runtime
# tesseract: pytesseract OCR for image/PDF ingestion.
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr libgl1 libglib2.0-0 curl \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --system --create-home --uid 10001 praxis
COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    HF_HOME=/home/praxis/.cache/huggingface \
    PRAXIS_DB_SHARED_ENGINE=true \
    PRAXIS_BLOB_STORE_ROOT=/data/attachments
WORKDIR /app
COPY pyproject.toml ./
COPY praxis ./praxis
COPY --from=web /web/praxis/web/console ./praxis/web/console
COPY --from=web /web/praxis/web/site ./praxis/web/site
RUN mkdir -p /data/attachments && chown -R praxis:praxis /data /app
USER praxis
EXPOSE 8077
# Liveness only: a database blip must not restart healthy replicas.
# Orchestrators should use /readyz for traffic gating.
HEALTHCHECK --interval=15s --timeout=3s --start-period=60s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8077/livez || exit 1
CMD ["uvicorn", "praxis.api.main:app", "--host", "0.0.0.0", "--port", "8077"]
