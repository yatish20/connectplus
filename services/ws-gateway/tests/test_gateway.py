"""Drive the gateway with real WebSockets (Starlette's TestClient) and the stack's Redis."""

import json
import os
import time
import uuid
from contextlib import contextmanager

os.environ.setdefault("ENV", "test")
os.environ.setdefault("REDIS_URL", os.getenv("TEST_REDIS_URL", "redis://localhost:6379/15"))

import jwt  # noqa: E402
import pytest  # noqa: E402
import redis as sync_redis  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

import cp_realtime  # noqa: E402
from cp_common import revoked_device_key  # noqa: E402
from ws_gateway.main import create_app, get_settings  # noqa: E402


@pytest.fixture
def r():
    client = sync_redis.Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
    try:
        client.ping()
    except Exception:
        pytest.skip("Redis not reachable")
    client.flushdb()
    yield client
    client.close()


@pytest.fixture
def gw(r):
    with TestClient(create_app(gateway_id="gw-test")) as client:
        yield client


def token(user_id: uuid.UUID, device_id: uuid.UUID | None = None, ttl: int = 900) -> str:
    s = get_settings()
    now = int(time.time())
    claims = {
        "sub": str(user_id),
        "did": str(device_id or uuid.uuid4()),
        "typ": "access",
        "iss": s.jwt_issuer,
        "iat": now,
        "exp": now + ttl,
    }
    return jwt.encode(claims, s.jwt_secret, algorithm=s.jwt_algorithm)


@contextmanager
def connect(gw, user_id: uuid.UUID, **kw):
    """An authenticated socket. Always used in a `with`, so the TestClient can shut down."""
    with gw.websocket_connect("/ws") as ws:
        ws.send_json({"type": "auth", "token": token(user_id, **kw)})
        assert ws.receive_json()["type"] == "ready"
        yield ws


def test_bad_token_is_closed_with_4001(gw):
    with gw.websocket_connect("/ws") as ws:
        ws.send_json({"type": "auth", "token": "nope"})
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code == 4001


def test_first_frame_must_be_auth(gw):
    with gw.websocket_connect("/ws") as ws:
        ws.send_json({"type": "ping"})
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code == 4001


def test_revoked_device_is_closed_with_4003(gw, r):
    device = uuid.uuid4()
    r.set(revoked_device_key(device), "1", ex=60)
    with gw.websocket_connect("/ws") as ws:
        ws.send_json({"type": "auth", "token": token(uuid.uuid4(), device)})
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code == 4003


def test_registers_presence_and_delivers_pushed_events(gw, r):
    asha, ben = uuid.uuid4(), uuid.uuid4()
    with connect(gw, asha) as ws_a, connect(gw, ben) as ws_b:
        assert r.hlen(cp_realtime.user_key(asha)) == 1

        # What chat-fanout does: publish to this gateway's channel, naming the users.
        event = {"type": "message.created", "message": {"body": "hi"}}
        payload = json.dumps({"users": [str(asha)], "event": event})
        r.publish(cp_realtime.gateway_channel("gw-test"), payload)
        assert ws_a.receive_json() == event

        # Ben wasn't named, so his socket only sees his own pong.
        ws_b.send_json({"type": "ping"})
        assert ws_b.receive_json() == {"type": "pong"}


def test_ping_notices_a_device_revoked_while_connected(gw, r):
    device = uuid.uuid4()
    with connect(gw, uuid.uuid4(), device_id=device) as ws:
        r.set(revoked_device_key(device), "1", ex=60)
        ws.send_json({"type": "ping"})
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code == 4003


def test_reauth_swaps_the_token_but_not_the_user(gw):
    user = uuid.uuid4()
    with connect(gw, user) as ws:
        ws.send_json({"type": "auth", "token": token(user)})
        assert ws.receive_json() == {"type": "reauthed"}
        ws.send_json({"type": "auth", "token": token(uuid.uuid4())})
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code == 4001


def test_disconnect_unregisters(gw, r):
    user = uuid.uuid4()
    with connect(gw, user):
        assert r.hlen(cp_realtime.user_key(user)) == 1
    # The server cleans up after the close; give it a moment.
    for _ in range(50):
        if r.hlen(cp_realtime.user_key(user)) == 0:
            break
        time.sleep(0.02)
    assert r.hlen(cp_realtime.user_key(user)) == 0
