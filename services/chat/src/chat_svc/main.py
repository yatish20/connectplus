from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Response
from redis.asyncio import Redis

from chat_svc.api import router
from chat_svc.events import EventBus, KafkaBus
from chat_svc.settings import Settings, get_settings
from chat_svc.store import ChatStore
from cp_common import RequestIdMiddleware, configure_logging


def create_app(
    settings: Settings | None = None,
    store: ChatStore | None = None,
    bus: EventBus | None = None,
    redis: Redis | None = None,
) -> FastAPI:
    """Tests pass a MemoryStore, a MemoryBus and a test Redis; production builds
    the real ones from settings."""
    settings = settings or get_settings()
    configure_logging(settings.service_name, settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if store is None:
            from chat_svc.scylla import ScyllaStore

            app.state.store = await ScyllaStore.connect(
                settings.scylla_contact_points,
                settings.scylla_port,
                settings.scylla_keyspace,
                settings.scylla_replication,
            )
        else:
            app.state.store = store
        app.state.bus = bus or await KafkaBus.start(settings.kafka_bootstrap, settings.events_topic)
        # Redis here only backs the revoked-device check and the rate limiter.
        app.state.redis = redis or Redis.from_url(settings.redis_url, decode_responses=True)
        yield
        await app.state.bus.close()
        await app.state.store.close()
        await app.state.redis.aclose()

    app = FastAPI(
        title="ConnectPlus chat-svc",
        version="0.1.0",
        lifespan=lifespan,
        docs_url="/chat/docs" if settings.is_dev else None,
        openapi_url="/chat/openapi.json" if settings.is_dev else None,
    )
    app.add_middleware(RequestIdMiddleware)
    app.include_router(router)

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    async def readyz(response: Response) -> dict[str, str]:
        checks = {"scylla": "ok", "redis": "ok"}
        try:
            await app.state.store.ping()
        except Exception:
            checks["scylla"] = "down"
        try:
            await app.state.redis.ping()
        except Exception:
            checks["redis"] = "down"
        if "down" in checks.values():
            response.status_code = 503
        return checks

    return app


app = create_app()
