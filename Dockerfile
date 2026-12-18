# Pinned versions keep the embedding fingerprint stable, so a rebuild never forces a new index.
FROM python:3.12.16-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS builder

ARG EMBED_MODEL=intfloat/multilingual-e5-large
ARG EMBED_MODEL_REVISION=3d7cfbdacd47fdda877c5cd8a79fbcc4f2a574f3
ARG RERANK_MODEL=BAAI/bge-reranker-v2-m3
ARG RERANK_MODEL_REVISION=953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e
ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HF_HOME=/opt/hf \
    EMBED_MODEL=${EMBED_MODEL} \
    EMBED_MODEL_REVISION=${EMBED_MODEL_REVISION} \
    RERANK_MODEL=${RERANK_MODEL} \
    RERANK_MODEL_REVISION=${RERANK_MODEL_REVISION} \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /build
RUN python -m venv /opt/venv
COPY App/requirements.lock ./requirements.lock
RUN pip install --require-hashes --extra-index-url https://download.pytorch.org/whl/cpu -r requirements.lock
RUN python -c "import os; from sentence_transformers import SentenceTransformer, CrossEncoder; SentenceTransformer(os.environ['EMBED_MODEL'], revision=os.environ['EMBED_MODEL_REVISION']); CrossEncoder(os.environ['RERANK_MODEL'], revision=os.environ['RERANK_MODEL_REVISION'])"

FROM python:3.12.16-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS runtime

ARG EMBED_MODEL=intfloat/multilingual-e5-large
ARG EMBED_MODEL_REVISION=3d7cfbdacd47fdda877c5cd8a79fbcc4f2a574f3
ARG RERANK_MODEL=BAAI/bge-reranker-v2-m3
ARG RERANK_MODEL_REVISION=953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HF_HOME=/opt/hf \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    EMBED_MODEL=${EMBED_MODEL} \
    EMBED_MODEL_REVISION=${EMBED_MODEL_REVISION} \
    RERANK_MODEL=${RERANK_MODEL} \
    RERANK_MODEL_REVISION=${RERANK_MODEL_REVISION} \
    PATH="/opt/venv/bin:$PATH"

# The base image is pinned, so it holds the system packages of the day it was built. Take their security fixes.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 appuser

WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY --from=builder /opt/hf /opt/hf
COPY App/main.py App/bootstrap.py App/prepare_index.py App/migrate.py App/worker.py ./App/
COPY App/shared/ ./App/shared/
COPY App/modules/ ./App/modules/
COPY App/config/ ./App/config/
COPY App/static/ ./App/static/
COPY data/index/ ./data/index/
COPY data/legal_source_versions.json ./data/
COPY data/staged_legal/ ./data/staged_legal/

# The build that runs, for the telemetry and the cache keys. Set last, so that a new value rebuilds nothing above.
ARG REVISION=dev
ENV APP_REVISION=${REVISION}
LABEL org.opencontainers.image.revision=${REVISION}

USER appuser
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=90s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)" || exit 1
# When the container is stopped, running requests get this long to finish. Keep the stop period of the container longer.
CMD ["uvicorn", "App.main:app", "--host", "0.0.0.0", "--port", "8000", "--timeout-graceful-shutdown", "50"]
