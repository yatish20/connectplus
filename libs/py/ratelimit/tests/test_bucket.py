"""Runs against a real Redis (REDIS_URL, default localhost:6379, db 15).

Start one with `make infra` or `docker compose -f infra/docker-compose.yml up -d redis`.
"""

import asyncio
import os
import uuid

import pytest
from redis.asyncio import Redis

from cp_ratelimit import TokenBucket

REDIS_URL = os.getenv("TEST_REDIS_URL", "redis://localhost:6379/15")


@pytest.fixture
async def redis():
    client = Redis.from_url(REDIS_URL)
    try:
        await client.ping()
    except Exception:
        pytest.skip(f"Redis not reachable at {REDIS_URL}")
    yield client
    await client.aclose()


@pytest.fixture
def key() -> str:
    return f"test:{uuid.uuid4()}"


async def test_allows_burst_up_to_capacity_then_blocks(redis, key):
    bucket = TokenBucket(redis, capacity=5, refill_per_sec=0.5)
    results = [await bucket.hit(key) for _ in range(6)]
    assert [r.allowed for r in results] == [True] * 5 + [False]
    assert results[-1].retry_after > 0


async def test_refills_over_time(redis, key):
    bucket = TokenBucket(redis, capacity=2, refill_per_sec=10)  # one token per 100 ms
    assert (await bucket.hit(key)).allowed
    assert (await bucket.hit(key)).allowed
    assert not (await bucket.hit(key)).allowed
    await asyncio.sleep(0.15)
    assert (await bucket.hit(key)).allowed


async def test_is_atomic_under_concurrency(redis, key):
    """50 concurrent requests against capacity 10: exactly 10 may pass."""
    bucket = TokenBucket(redis, capacity=10, refill_per_sec=0.001)
    results = await asyncio.gather(*(bucket.hit(key) for _ in range(50)))
    assert sum(r.allowed for r in results) == 10


async def test_keys_are_independent(redis, key):
    bucket = TokenBucket(redis, capacity=1, refill_per_sec=0.001)
    assert (await bucket.hit(key + ":a")).allowed
    assert (await bucket.hit(key + ":b")).allowed
    assert not (await bucket.hit(key + ":a")).allowed


async def test_cost_larger_than_balance_is_rejected(redis, key):
    bucket = TokenBucket(redis, capacity=3, refill_per_sec=1)
    assert not (await bucket.hit(key, cost=4)).allowed
    assert (await bucket.hit(key, cost=3)).allowed


async def test_idle_bucket_expires(redis, key):
    bucket = TokenBucket(redis, capacity=1, refill_per_sec=1, prefix="rl")
    await bucket.hit(key)
    ttl = await redis.pttl(f"rl:{key}")
    assert 0 < ttl <= 2000
