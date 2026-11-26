# Support-agent brain (FastAPI + LangGraph). Build context: services/api
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 FASTEMBED_CACHE_PATH=/opt/models
WORKDIR /app
# Dependencies only (the app runs from source so data/ and sql/ resolve next to it).
COPY pyproject.toml ./
RUN python -c "import tomllib; print('\n'.join(tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']))" \
      > /tmp/requirements.txt && pip install -r /tmp/requirements.txt
COPY app ./app
COPY data ./data
COPY sql ./sql
# Bake the ONNX embedder + reranker (~150 MB) into the image so cold starts don't download them.
RUN python -c "from app.rag.embed import warm_up; warm_up()"
RUN useradd --create-home --uid 10001 app && chown -R app /opt/models /app
USER app
EXPOSE 8080
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080} --proxy-headers --forwarded-allow-ips='*'"]
