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


class FakeMailer:
    """Collects emails instead of sending them, so tests can read the links."""

    def __init__(self) -> None:
        self.outbox: list[dict] = []

    async def send(self, to: str, subject: str, body: str) -> None:
        self.outbox.append({"to": to, "subject": subject, "body": body})

    def link(self, to: str, path: str) -> str:
        """The token from the last email to `to` linking to `path`."""
        for mail in reversed(self.outbox):
            if mail["to"] == to and f"{path}?token=" in mail["body"]:
                return mail["body"].split(f"{path}?token=")[1].split()[0]
        raise AssertionError(f"no {path} email to {to}")


@pytest.fixture
def mailer() -> FakeMailer:
    return FakeMailer()


@pytest.fixture
async def app(redis, mailer):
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

    app = create_app(redis=redis, mailer=mailer)
    app.state.engine = engine
    app.state.sessionmaker = make_sessionmaker(engine)
    app.state.redis = redis
    yield app
    await engine.dispose()


@pytest.fixture
async def client(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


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
