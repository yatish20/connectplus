"""Tests run against SQLite by default (no setup needed) and a real Redis.

Set TEST_DATABASE_URL to a Postgres URL to run the same suite against Postgres,
as CI does."""

import os
import uuid

os.environ.setdefault("ENV", "test")
os.environ["DATABASE_URL"] = os.getenv("TEST_DATABASE_URL", "sqlite+aiosqlite:///:memory:")
os.environ.setdefault("REDIS_URL", os.getenv("TEST_REDIS_URL", "redis://localhost:6379/15"))

import pytest  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from redis.asyncio import Redis  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from auth_svc.db import make_sessionmaker  # noqa: E402
from auth_svc.main import create_app  # noqa: E402
from auth_svc.models import Base  # noqa: E402


@pytest.fixture
async def redis():
    client = Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
    try:
        await client.ping()
    except Exception:
        pytest.skip("Redis not reachable; start it with `make infra`")
    await client.flushdb()
    yield client
    await client.aclose()


@pytest.fixture
async def client(redis):
    url = os.environ["DATABASE_URL"]
    if url.startswith("sqlite"):
        # One shared in-memory database for the whole test.
        engine = create_async_engine(
            url, poolclass=StaticPool, connect_args={"check_same_thread": False}
        )
    else:
        engine = create_async_engine(url)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)

    app = create_app(redis=redis)
    app.state.engine = engine
    app.state.sessionmaker = make_sessionmaker(engine)
    app.state.redis = redis

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c

    await engine.dispose()


def new_user_payload(**overrides) -> dict:
    data = {
        "email": f"user-{uuid.uuid4().hex[:8]}@example.com",
        "password": "correct horse battery",
        "display_name": "Asha",
        "device_name": "Pixel 9",
        "platform": "android",
    }
    data.update(overrides)
    return data
