# Build from the repo root:  docker build -f services/auth/Dockerfile .
# ---------- build stage: resolve and install deps with uv ----------
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app

# Lockfile and manifests first, so dependency layers are cached between code changes.
COPY pyproject.toml uv.lock ./
COPY libs/py libs/py
COPY services services
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --package auth-svc --no-editable

# ---------- runtime stage: just the venv and migrations ----------
FROM python:3.12-slim
RUN useradd --create-home --uid 10001 app
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY services/auth/alembic.ini services/auth/alembic.ini
COPY services/auth/migrations services/auth/migrations
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
USER app
WORKDIR /app/services/auth
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --retries=5 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz')"
# Migrations run as a separate one-shot container (auth-migrate in compose,
# a pre-deploy Job in Kubernetes) so many replicas never race on schema changes.
CMD ["uvicorn", "auth_svc.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
