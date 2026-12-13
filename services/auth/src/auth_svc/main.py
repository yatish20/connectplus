import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Response
from redis.asyncio import Redis
from sqlalchemy import text

from auth_svc import service
from auth_svc.api import router
from auth_svc.db import make_engine, make_sessionmaker
from auth_svc.mailer import Mailer, make_mailer
from auth_svc.settings import Settings, get_settings
from cp_common import RequestIdMiddleware, configure_logging

log = logging.getLogger("auth.main")

PURGE_LOCK = "lock:auth:purge-refresh-tokens"


async def purge_once(app: FastAPI, lock_ttl_s: int) -> int | None:
    """Delete expired refresh tokens, if this replica wins the lock.

    Every replica wakes up on the same schedule; the Redis SET NX lock lets exactly
    one of them do the work per round. Returns the number deleted, or None when
    another replica holds the lock."""
    if not await app.state.redis.set(PURGE_LOCK, "1", nx=True, ex=lock_ttl_s):
        return None
    async with app.state.sessionmaker() as session:
        deleted = await service.purge_expired_refresh_tokens(session)
    log.info("refresh_tokens_purged", extra={"extra_fields": {"deleted": deleted}})
    return deleted


async def _purge_forever(app: FastAPI, every_s: int) -> None:
    while True:
        await asyncio.sleep(every_s)
        try:
            await purge_once(app, lock_ttl_s=max(1, every_s - 5))
        except Exception:
            log.exception("refresh_token_purge_failed")


def create_app(
    settings: Settings | None = None,
    redis: Redis | None = None,
    mailer: Mailer | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.service_name, settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = make_engine(settings.database_url)
        app.state.engine = engine
        app.state.sessionmaker = make_sessionmaker(engine)
        app.state.redis = redis or Redis.from_url(settings.redis_url, decode_responses=True)
        purge = None
        if settings.token_purge_interval_s > 0:
            purge = asyncio.create_task(_purge_forever(app, settings.token_purge_interval_s))
        yield
        if purge:
            purge.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await purge
        await app.state.redis.aclose()
        await engine.dispose()

    app = FastAPI(
        title="ConnectPlus auth-svc",
        version="0.2.0",
        lifespan=lifespan,
        docs_url="/auth/docs" if settings.is_dev else None,
        openapi_url="/auth/openapi.json" if settings.is_dev else None,
    )
    app.state.mailer = mailer or make_mailer(settings)
    app.add_middleware(RequestIdMiddleware)
    app.include_router(router)

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        """Liveness: the process is up."""
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    async def readyz(response: Response) -> dict[str, str]:
        """Readiness: dependencies reachable, so the load balancer may send traffic."""
        checks = {"db": "ok", "redis": "ok"}
        try:
            async with app.state.engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        except Exception:
            checks["db"] = "down"
        try:
            await app.state.redis.ping()
        except Exception:
            checks["redis"] = "down"
        if "down" in checks.values():
            response.status_code = 503
        return checks

    return app


app = create_app()
