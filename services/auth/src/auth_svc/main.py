from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Response
from redis.asyncio import Redis
from sqlalchemy import text

from auth_svc.api import router
from auth_svc.db import make_engine, make_sessionmaker
from auth_svc.settings import Settings, get_settings
from cp_common import RequestIdMiddleware, configure_logging


def create_app(settings: Settings | None = None, redis: Redis | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.service_name, settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = make_engine(settings.database_url)
        app.state.engine = engine
        app.state.sessionmaker = make_sessionmaker(engine)
        app.state.redis = redis or Redis.from_url(settings.redis_url, decode_responses=True)
        yield
        await app.state.redis.aclose()
        await engine.dispose()

    app = FastAPI(
        title="ConnectPlus auth-svc",
        version="0.1.0",
        lifespan=lifespan,
        docs_url="/auth/docs" if settings.is_dev else None,
        openapi_url="/auth/openapi.json" if settings.is_dev else None,
    )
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
