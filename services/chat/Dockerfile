# Build from the repo root:  docker build -f services/chat/Dockerfile .
# One image, three commands (see infra/docker-compose.yml):
#   chat-migrate  python -m chat_svc.setup    create Scylla tables + the Kafka topic, then exit
#   chat          uvicorn chat_svc.main:app   the HTTP API
#   chat-fanout   python -m chat_svc.fanout   Kafka -> WebSocket gateways
# ---------- build stage ----------
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY libs/py libs/py
COPY services services
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --package chat-svc --no-editable

# ---------- runtime stage ----------
FROM python:3.12-slim
RUN useradd --create-home --uid 10001 app
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
USER app
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --retries=5 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz')"
CMD ["uvicorn", "chat_svc.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
