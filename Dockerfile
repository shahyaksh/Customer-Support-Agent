# The whole app in one image: the Next.js UI (built to static files) served by the FastAPI brain.
# Build from the repo root:  docker build -t support-agent .

# ── 1. the web UI → static files ───────────────────────────────────────────
FROM node:22-slim AS web
WORKDIR /web
COPY apps/web/package.json apps/web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY apps/web ./
# Empty API URL: the UI calls the API on its own origin.
ENV NEXT_PUBLIC_API_URL="" NEXT_TELEMETRY_DISABLED=1
RUN npm run build

# ── 2. the API, with the UI and the ONNX models baked in ────────────────────
FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 FASTEMBED_CACHE_PATH=/opt/models
WORKDIR /app
# Dependencies first (cached until pyproject.toml changes); the app runs from source so data/ and sql/ resolve.
COPY services/api/pyproject.toml ./
RUN python -c "import tomllib; print('\n'.join(tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']))" \
      > /tmp/requirements.txt && pip install -r /tmp/requirements.txt
COPY services/api/app/rag/embed.py ./app/rag/embed.py
# Bake the embedder + reranker (~150 MB) so a new instance never downloads them.
RUN python -c "import sys; sys.path.insert(0, 'app/rag'); from embed import warm_up; warm_up()" && rm -rf app
COPY services/api/app ./app
COPY services/api/data ./data
COPY services/api/sql ./sql
COPY --from=web /web/out ./web
RUN useradd --create-home --uid 10001 app && chown -R app /opt/models /app
USER app
EXPOSE 8080
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080} --proxy-headers --forwarded-allow-ips='*'"]
