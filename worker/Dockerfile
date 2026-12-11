# The live lookup worker. Build context: the repo root (render.yaml sets it).
# Holds no secrets: the config, the database snapshot and the keys arrive at runtime from env.
FROM python:3.11-slim

COPY --from=ghcr.io/astral-sh/uv:0.11.8 /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 PYTHONUNBUFFERED=1 \
    PATH=/app/.venv/bin:$PATH \
    TRIPWIRE_DBT_THREADS=1 TRIPWIRE_DUCKDB_THREADS=1 TRIPWIRE_DUCKDB_MEMORY=256MB

# dependencies first (cached between builds), then the code
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --extra worker --no-install-project
COPY src ./src
COPY dbt ./dbt
COPY config/example.yaml ./config/example.yaml
RUN uv sync --frozen --no-dev --extra worker && mkdir -p data/seeds data/cache && useradd -m worker && chown -R worker /app
USER worker

# Render sets PORT; 10000 is its default
CMD ["sh", "-c", "uvicorn tripwire.worker:app --host 0.0.0.0 --port ${PORT:-10000} --workers 1"]
