import json
import os
import time
import uuid

import pytest
from redis.asyncio import Redis

import cp_realtime as rt


@pytest.fixture
async def redis():
    client = Redis.from_url(
        os.getenv("TEST_REDIS_URL", "redis://localhost:6379/15"), decode_responses=True
    )
    try:
        await client.ping()
    except Exception:
        pytest.skip("Redis not reachable")
    await client.flushdb()
    yield client
    await client.aclose()


async def _listen(redis: Redis, gateway_id: str):
    pubsub = redis.pubsub()
    await pubsub.subscribe(rt.gateway_channel(gateway_id))
    await pubsub.get_message(timeout=1)  # the subscribe confirmation
    return pubsub


async def _next(pubsub) -> dict:
    msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=2)
    assert msg is not None, "nothing was published"
    return json.loads(msg["data"])


async def test_push_groups_users_by_gateway(redis):
    asha, ben, cara = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await rt.register(redis, asha, "laptop", "gw-a")
    await rt.register(redis, asha, "phone", "gw-b")
    await rt.register(redis, ben, "laptop", "gw-a")
    a, b = await _listen(redis, "gw-a"), await _listen(redis, "gw-b")

    sent = await rt.push(redis, [asha, ben, cara], {"type": "hello"})

    assert sent == 2  # one publish per gateway, not per user or socket
    assert await _next(a) == {"users": sorted([str(asha), str(ben)]), "event": {"type": "hello"}}
    assert await _next(b) == {"users": [str(asha)], "event": {"type": "hello"}}
    await a.aclose()
    await b.aclose()


async def test_offline_users_get_nothing(redis):
    assert await rt.push(redis, [uuid.uuid4()], {"type": "hello"}) == 0


async def test_unregister_and_expired_entries(redis):
    asha = uuid.uuid4()
    await rt.register(redis, asha, "laptop", "gw-a")
    assert await rt.online(redis, asha)
    await rt.unregister(redis, asha, "laptop")
    assert not await rt.online(redis, asha)

    # A gateway that crashed never unregisters; its entry runs out instead.
    expired = f"gw-dead {int(time.time()) - 1}"
    await redis.hset(rt.user_key(asha), "ghost", expired)
    assert not await rt.online(redis, asha)
    assert not await redis.hexists(rt.user_key(asha), "ghost")  # and gets cleaned up
