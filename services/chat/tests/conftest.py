"""chat-svc tests: an in-memory store and event bus, the stack's Redis.

Set TEST_SCYLLA_HOSTS (e.g. "scylla") to also run the store contract tests against a
real ScyllaDB, as `python scripts/dev.py ci` does."""

import os
import time
import uuid

os.environ.setdefault("ENV", "test")
os.environ.setdefault("REDIS_URL", os.getenv("TEST_REDIS_URL", "redis://localhost:6379/15"))

import jwt  # noqa: E402
import pytest  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from redis.asyncio import Redis  # noqa: E402

from chat_svc.events import MemoryBus  # noqa: E402
from chat_svc.main import create_app  # noqa: E402
from chat_svc.settings import get_settings  # noqa: E402
from chat_svc.store import MemoryStore  # noqa: E402


@pytest.fixture
async def redis():
    client = Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
    try:
        await client.ping()
    except Exception:
        pytest.skip("Redis not reachable; start the stack with `python scripts/dev.py up`")
    await client.flushdb()
    yield client
    await client.aclose()


@pytest.fixture
def bus() -> MemoryBus:
    return MemoryBus()


@pytest.fixture
def store() -> MemoryStore:
    return MemoryStore()


@pytest.fixture
async def client(redis, bus, store):
    app = create_app(store=store, bus=bus, redis=redis)
    # httpx doesn't run the lifespan, so wire the state by hand.
    app.state.store, app.state.bus, app.state.redis = store, bus, redis
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


class Person:
    """A signed-in user, with a token minted the way auth-svc mints them."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.id = uuid.uuid4()
        self.device_id = uuid.uuid4()
        s = get_settings()
        now = int(time.time())
        token = jwt.encode(
            {
                "sub": str(self.id),
                "did": str(self.device_id),
                "typ": "access",
                "iss": s.jwt_issuer,
                "iat": now,
                "exp": now + 900,
            },
            s.jwt_secret,
            algorithm=s.jwt_algorithm,
        )
        self.headers = {"Authorization": f"Bearer {token}"}
        self.token = token


@pytest.fixture
def asha() -> Person:
    return Person("Asha")


@pytest.fixture
def ben() -> Person:
    return Person("Ben")
