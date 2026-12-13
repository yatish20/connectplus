"""ws-gateway: one WebSocket per open app, events pushed down it.

The conversation on one socket:

    client                                   gateway
    ------                                   -------
    connect  wss://api/ws               ->   accept
    {"type":"auth","token":"<access>"}  ->   check the JWT (+ revoked device)
                                        <-   {"type":"ready","user_id":"..."}
                                        <-   {"type":"message.created", ...}   (pushed)
    {"type":"ping"}   (every 25s)       ->   refresh presence, re-check revocation
                                        <-   {"type":"pong"}
    {"type":"auth","token":"<new>"}     ->   swap in a fresh token before the old
                                        <-   {"type":"reauthed"}                expires

Why the token goes in the first message and not the URL: URLs end up in proxy and
access logs. Close codes tell the client what to do next:

    4001  token missing, invalid or expired   -> refresh the token, reconnect
    4003  device signed out                   -> go to the login screen
    4008  no auth message in time             -> reconnect

Each gateway instance subscribes to one Redis channel, ws:gw:<its id>. Whoever wants
to reach a user looks up which gateways hold that user's sockets (cp_realtime) and
publishes there. So gateways never talk to each other, and you can run as many as
you need behind the load balancer.
"""

import asyncio
import contextlib
import json
import logging
import os
import socket
import time
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from redis.asyncio import Redis

import cp_realtime
from cp_common import (
    AuthUser,
    BaseServiceSettings,
    configure_logging,
    decode_access_token,
    is_device_revoked,
)

log = logging.getLogger("ws.gateway")

AUTH_FAILED, REVOKED, AUTH_TIMEOUT = 4001, 4003, 4008


class Settings(BaseServiceSettings):
    service_name: str = "ws-gateway"
    auth_timeout_s: float = 5
    idle_timeout_s: float = 60  # no ping for this long -> the client is gone
    send_queue_size: int = 256  # a client this far behind is dropped, not waited for


@lru_cache
def get_settings() -> Settings:
    return Settings()


@dataclass(eq=False)
class Connection:
    ws: WebSocket
    user: AuthUser
    id: str = field(default_factory=cp_realtime.new_id)
    queue: asyncio.Queue[dict[str, Any]] = field(default_factory=lambda: asyncio.Queue(256))

    async def writer(self) -> None:
        """Send queued events in order. One writer per socket, so a slow client only
        slows itself down."""
        with contextlib.suppress(Exception):  # the socket closed; the reader cleans up
            while True:
                event = await self.queue.get()
                await self.ws.send_text(json.dumps(event))

    def offer(self, event: dict[str, Any]) -> bool:
        try:
            self.queue.put_nowait(event)
            return True
        except asyncio.QueueFull:
            return False


@dataclass
class Hub:
    """The sockets this instance holds, by user."""

    gateway_id: str
    by_user: dict[str, set[Connection]] = field(default_factory=lambda: defaultdict(set))

    def add(self, conn: Connection) -> None:
        self.by_user[str(conn.user.user_id)].add(conn)

    def remove(self, conn: Connection) -> None:
        conns = self.by_user.get(str(conn.user.user_id))
        if conns is not None:
            conns.discard(conn)
            if not conns:
                del self.by_user[str(conn.user.user_id)]

    def deliver(self, users: list[str], event: dict[str, Any]) -> int:
        sent = 0
        for uid in users:
            for conn in list(self.by_user.get(uid, ())):
                if conn.offer(event):
                    sent += 1
                else:
                    log.warning("slow_client_dropped", extra={"extra_fields": {"conn": conn.id}})
                    asyncio.create_task(_close(conn.ws, 1013, "too_slow"))
        return sent

    @property
    def connections(self) -> int:
        return sum(len(c) for c in self.by_user.values())


async def _close(ws: WebSocket, code: int, reason: str) -> None:
    with contextlib.suppress(Exception):
        await ws.close(code=code, reason=reason)


async def _listen(redis: Redis, hub: Hub, ready: asyncio.Event) -> None:
    """Forward events published to this gateway's channel to its sockets."""
    pubsub = redis.pubsub()
    await pubsub.subscribe(cp_realtime.gateway_channel(hub.gateway_id))
    ready.set()
    try:
        async for msg in pubsub.listen():
            if msg.get("type") != "message":
                continue
            try:
                data = json.loads(msg["data"])
                hub.deliver(data["users"], data["event"])
            except Exception:
                log.exception("bad_gateway_message")
    finally:
        await pubsub.aclose()


def _authenticate(frame: Any, settings: Settings) -> AuthUser:
    if not isinstance(frame, dict) or frame.get("type") != "auth":
        raise HTTPException(401, "auth_required")
    return decode_access_token(str(frame.get("token", "")), settings)


def create_app(settings: Settings | None = None, gateway_id: str | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.service_name, settings.log_level)
    hub = Hub(gateway_id or f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.redis = Redis.from_url(settings.redis_url, decode_responses=True)
        ready = asyncio.Event()
        listener = asyncio.create_task(_listen(app.state.redis, hub, ready))
        await asyncio.wait_for(ready.wait(), timeout=10)
        log.info("gateway_started", extra={"extra_fields": {"gateway_id": hub.gateway_id}})
        yield
        listener.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await listener
        await app.state.redis.aclose()

    app = FastAPI(title="ConnectPlus ws-gateway", version="0.1.0", lifespan=lifespan)
    app.state.hub = hub

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, Any]:
        return {"status": "ok", "gateway_id": hub.gateway_id, "connections": hub.connections}

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket) -> None:
        redis: Redis = app.state.redis
        await ws.accept()

        # 1. The first message must authenticate, and soon.
        try:
            frame = await asyncio.wait_for(ws.receive_json(), timeout=settings.auth_timeout_s)
            user = _authenticate(frame, settings)
        except TimeoutError:
            return await _close(ws, AUTH_TIMEOUT, "auth_timeout")
        except (HTTPException, ValueError):
            return await _close(ws, AUTH_FAILED, "auth_failed")
        except WebSocketDisconnect:
            return
        if await is_device_revoked(redis, user.device_id):
            return await _close(ws, REVOKED, "device_revoked")

        # 2. Register the socket so events can find it.
        conn = Connection(ws, user, queue=asyncio.Queue(settings.send_queue_size))
        hub.add(conn)
        await cp_realtime.register(redis, user.user_id, conn.id, hub.gateway_id)
        writer = asyncio.create_task(conn.writer())
        conn.offer({"type": "ready", "user_id": str(user.user_id), "conn_id": conn.id})

        # 3. Read client frames until it goes away.
        try:
            while True:
                frame = await asyncio.wait_for(ws.receive_json(), timeout=settings.idle_timeout_s)
                kind = frame.get("type") if isinstance(frame, dict) else None
                if kind == "ping":
                    if conn.user.expires_at and time.time() >= conn.user.expires_at:
                        return await _close(ws, AUTH_FAILED, "token_expired")
                    if await is_device_revoked(redis, conn.user.device_id):
                        return await _close(ws, REVOKED, "device_revoked")
                    await cp_realtime.register(redis, user.user_id, conn.id, hub.gateway_id)
                    conn.offer({"type": "pong"})
                elif kind == "auth":
                    try:
                        fresh = _authenticate(frame, settings)
                    except HTTPException:
                        return await _close(ws, AUTH_FAILED, "auth_failed")
                    if fresh.user_id != conn.user.user_id:
                        return await _close(ws, AUTH_FAILED, "user_mismatch")
                    conn.user = fresh
                    conn.offer({"type": "reauthed"})
        except (WebSocketDisconnect, TimeoutError, ValueError):
            pass
        finally:
            hub.remove(conn)
            writer.cancel()
            with contextlib.suppress(Exception):
                await cp_realtime.unregister(redis, user.user_id, conn.id)

    return app


app = create_app()
