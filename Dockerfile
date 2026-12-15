FROM python:3.12-slim AS builder

ARG EMBED_MODEL=intfloat/multilingual-e5-large
ARG EMBED_MODEL_REVISION=main
ARG RERANK_MODEL=BAAI/bge-reranker-v2-m3
ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HF_HOME=/opt/hf \
    EMBED_MODEL=${EMBED_MODEL} \
    EMBED_MODEL_REVISION=${EMBED_MODEL_REVISION} \
    RERANK_MODEL=${RERANK_MODEL} \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /build
RUN python -m venv /opt/venv
RUN pip install torch --index-url https://download.pytorch.org/whl/cpu
COPY App/requirements.txt ./requirements.txt
RUN pip install -r requirements.txt
RUN python -c "import os; from sentence_transformers import SentenceTransformer, CrossEncoder; SentenceTransformer(os.environ['EMBED_MODEL'], revision=os.environ['EMBED_MODEL_REVISION']); CrossEncoder(os.environ['RERANK_MODEL'])"

FROM python:3.12-slim AS runtime

ARG EMBED_MODEL=intfloat/multilingual-e5-large
ARG EMBED_MODEL_REVISION=main
ARG RERANK_MODEL=BAAI/bge-reranker-v2-m3
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HF_HOME=/opt/hf \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    EMBED_MODEL=${EMBED_MODEL} \
    EMBED_MODEL_REVISION=${EMBED_MODEL_REVISION} \
    RERANK_MODEL=${RERANK_MODEL} \
    PATH="/opt/venv/bin:$PATH"

RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 appuser

WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY --from=builder /opt/hf /opt/hf
COPY App/main.py App/bootstrap.py App/prepare_index.py ./App/
COPY App/domain/ ./App/domain/
COPY App/application/ ./App/application/
COPY App/infrastructure/ ./App/infrastructure/
COPY App/presentation/ ./App/presentation/
COPY App/config/ ./App/config/
COPY App/static/ ./App/static/
COPY data/index/ ./data/index/
COPY data/legal_source_versions.json ./data/
COPY data/staged_legal/ ./data/staged_legal/

RUN install -d -m 0700 -o appuser -g appuser /app/var/accounts

USER appuser
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=90s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)" || exit 1
CMD ["uvicorn", "App.main:app", "--host", "0.0.0.0", "--port", "8000"]
