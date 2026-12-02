FROM python:3.12-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1
ENV UV_LINK_MODE=copy

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
RUN uv sync --frozen --no-dev

FROM python:3.12-slim AS runtime

RUN useradd --create-home --shell /bin/bash vektor
WORKDIR /app

COPY --from=builder --chown=vektor:vektor /app/.venv /app/.venv
COPY --from=builder --chown=vektor:vektor /app/src /app/src

ENV PATH="/app/.venv/bin:$PATH"
ENV PYTHONPATH="/app/src"
ENV VEKTOR_HOST="0.0.0.0"
# Platforms inject PORT and route only to it; 8000 is the fallback for a bare container.
ENV PORT="8000"

USER vektor
EXPOSE 8000

# Readiness, not liveness: a container that cannot reach its database is of no use to a
# load balancer, so the platform must be told to replace it.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '8000') + '/health/ready', timeout=4)"

# Shell form so ${PORT} expands. Proxy headers are trusted because the container is only
# reachable through the platform's proxy; set FORWARDED_ALLOW_IPS when that is not true.
CMD ["sh", "-c", "exec uvicorn api.main:app --host ${VEKTOR_HOST:-0.0.0.0} --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips ${FORWARDED_ALLOW_IPS:-*}"]
