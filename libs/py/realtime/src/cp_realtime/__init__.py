"""Who is connected where: the contract between ws-gateway and the services that push events.

Each ws-gateway instance has an id and listens on its own Redis channel:

    ws:gw:<gateway_id>                 channel   {"users": [...], "event": {...}}

and records every open socket under the user it belongs to:

    ws:user:<user_id>                  hash      <conn_id> -> "<gateway_id> <expires_unix>"

Example: Asha has a laptop on gateway A and a phone on gateway B.

    ws:user:asha = {c1: "A 1765540000", c2: "B 1765540010"}

To push a message to Asha and Ben, `push()` reads both hashes, groups the live
connections by gateway, and publishes once per gateway; each gateway then writes to
its own sockets. A crashed gateway can't clean up after itself, so every entry
carries an expiry that the client's pings keep moving forward, and `push()` drops
entries that have run out.
"""

import json
import time
import uuid
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from redis.asyncio import Redis

PRESENCE_TTL_S = 90  # clients ping every 25s, so a live socket never gets close to this


def user_key(user_id: uuid.UUID | str) -> str:
    return f"ws:user:{user_id}"


def gateway_channel(gateway_id: str) -> str:
    return f"ws:gw:{gateway_id}"


async def register(
    redis: Redis,
    user_id: uuid.UUID,
    conn_id: str,
    gateway_id: str,
    ttl_s: int = PRESENCE_TTL_S,
) -> None:
    """Record (or refresh) one open socket. Call on connect and on every ping."""
    key = user_key(user_id)
    async with redis.pipeline(transaction=False) as pipe:
        pipe.hset(key, conn_id, f"{gateway_id} {int(time.time()) + ttl_s}")
        pipe.expire(key, ttl_s)
        await pipe.execute()


async def unregister(redis: Redis, user_id: uuid.UUID, conn_id: str) -> None:
    await redis.hdel(user_key(user_id), conn_id)


async def online(redis: Redis, user_id: uuid.UUID) -> bool:
    return bool(await _live_gateways(redis, [str(user_id)]))


async def _live_gateways(redis: Redis, user_ids: list[str]) -> dict[str, set[str]]:
    """gateway_id -> the users (of `user_ids`) with a live socket on it."""
    now = int(time.time())
    async with redis.pipeline(transaction=False) as pipe:
        for uid in user_ids:
            pipe.hgetall(user_key(uid))
        tables = await pipe.execute()

    by_gateway: dict[str, set[str]] = defaultdict(set)
    stale: list[tuple[str, str]] = []
    for uid, conns in zip(user_ids, tables, strict=True):
        for conn_id, value in conns.items():
            gateway_id, _, expires = value.partition(" ")
            if int(expires or 0) < now:
                stale.append((uid, conn_id))
            else:
                by_gateway[gateway_id].add(uid)
    if stale:
        async with redis.pipeline(transaction=False) as pipe:
            for uid, conn_id in stale:
                pipe.hdel(user_key(uid), conn_id)
            await pipe.execute()
    return by_gateway


async def push(redis: Redis, user_ids: Iterable[uuid.UUID | str], event: dict[str, Any]) -> int:
    """Deliver `event` to every live socket of these users. Returns how many gateways
    it went to. Offline users get nothing here: they catch up over REST when they
    reconnect (and, from Phase 2, through push notifications)."""
    ids = sorted({str(u) for u in user_ids})
    if not ids:
        return 0
    by_gateway = await _live_gateways(redis, ids)
    if not by_gateway:
        return 0
    async with redis.pipeline(transaction=False) as pipe:
        for gateway_id, users in by_gateway.items():
            payload = json.dumps({"users": sorted(users), "event": event}, default=str)
            pipe.publish(gateway_channel(gateway_id), payload)
        await pipe.execute()
    return len(by_gateway)


def new_id() -> str:
    return uuid.uuid4().hex


__all__ = [
    "PRESENCE_TTL_S",
    "gateway_channel",
    "new_id",
    "online",
    "push",
    "register",
    "unregister",
    "user_key",
]
