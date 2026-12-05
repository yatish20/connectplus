import logging
import time
import uuid
from contextvars import ContextVar

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
log = logging.getLogger("cp.request")


class RequestIdMiddleware(BaseHTTPMiddleware):
    """Reuse the gateway's X-Request-ID (Kong correlation-id plugin) or mint one,
    expose it to logs through a contextvar, and log one line per request."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        rid = request.headers.get("x-request-id") or str(uuid.uuid4())
        token = request_id_var.set(rid)
        start = time.perf_counter()
        try:
            response = await call_next(request)
        finally:
            request_id_var.reset(token)
        elapsed_ms = round((time.perf_counter() - start) * 1000, 1)
        response.headers["x-request-id"] = rid
        log.info(
            "request",
            extra={
                "extra_fields": {
                    "request_id": rid,
                    "method": request.method,
                    "path": request.url.path,
                    "status": response.status_code,
                    "ms": elapsed_ms,
                }
            },
        )
        return response


def client_ip(request: Request) -> str:
    """Client address as the gateway saw it.

    Kong appends the caller's address to X-Forwarded-For. Only trust this header
    because services are reachable solely through the gateway (Kubernetes network
    policy in prod, the private compose network locally)."""
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"
