# The HTTP API in deterministic mode: rules only, no provider, no key, zero LLM cost.
# Build: docker build -t dee .   Run: docker run --rm -p 8000:8000 dee
# OTLP export needs the `otlp` extra: add `--extra otlp` to both `uv sync` lines.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.1 /uv /bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Locked runtime dependencies first, so source edits reuse this layer.
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-default-groups --no-install-project

COPY src ./src
RUN uv sync --frozen --no-default-groups --no-editable

RUN useradd --system --uid 10001 --home-dir /app dee && mkdir /app/.runs && chown dee /app/.runs
USER dee

ENV PROVIDER_MODE=deterministic \
    RUNS_DIR=/app/.runs

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]
CMD ["dee", "serve", "--host", "0.0.0.0", "--port", "8000"]
