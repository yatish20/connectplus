"""End-to-end check of the running stack, through the Kong gateway.

    python scripts/dev.py smoke

Uses only the standard library, so it runs anywhere Python does. Each step prints
what it proves. Exits non-zero on the first failure.
"""

from __future__ import annotations

import base64
import json
import os
import socket
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

GW = os.getenv("GW", "http://localhost:8000")
MAIL = os.getenv("MAIL", "http://localhost:8025")
WEB_ORIGIN = os.getenv("WEB_ORIGIN", "http://localhost:3000")


def call(method: str, path: str, body: dict | None = None, headers: dict | None = None):
    """Returns (status, headers, json-or-None). Never raises on HTTP errors."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(GW + path, data=data, method=method, headers=headers or {})
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read()
            return resp.status, resp.headers, json.loads(raw) if raw else None
    except urllib.error.HTTPError as err:
        raw = err.read()
        return err.code, err.headers, json.loads(raw) if raw else None


class WebSocket:
    """Just enough of a WebSocket client (RFC 6455) for the smoke test: text frames,
    close, ping. The standard library has none, and this script avoids pip installs."""

    def __init__(self, url: str) -> None:
        parsed = urllib.parse.urlparse(url)
        self.sock = socket.create_connection((parsed.hostname, parsed.port or 80), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(
            (
                f"GET {parsed.path} HTTP/1.1\r\nHost: {parsed.netloc}\r\n"
                "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
            ).encode()
        )
        self.buf = b""
        while b"\r\n\r\n" not in self.buf:
            self.buf += self.sock.recv(4096)
        head, self.buf = self.buf.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise RuntimeError(f"upgrade refused: {head[:80]!r}")

    def _read(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("socket closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _frame(self, opcode: int, payload: bytes) -> None:
        mask = os.urandom(4)  # clients must mask every frame
        size = len(payload)
        head = bytes([0x80 | opcode])
        if size < 126:
            head += bytes([0x80 | size])
        else:
            head += bytes([0x80 | 126]) + struct.pack("!H", size)
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def send(self, obj: dict) -> None:
        self._frame(0x1, json.dumps(obj).encode())

    def recv(self, timeout: float = 10) -> dict:
        self.sock.settimeout(timeout)
        while True:
            b0, b1 = self._read(2)
            size = b1 & 0x7F
            if size == 126:
                size = struct.unpack("!H", self._read(2))[0]
            elif size == 127:
                size = struct.unpack("!Q", self._read(8))[0]
            payload = self._read(size)
            opcode = b0 & 0x0F
            if opcode == 0x1:
                return json.loads(payload)
            if opcode == 0x8:
                code = struct.unpack("!H", payload[:2])[0] if len(payload) >= 2 else 1005
                raise ConnectionError(f"closed by server: {code}")
            if opcode == 0x9:
                self._frame(0xA, payload)

    def wait_for(self, kind: str, timeout: float = 10) -> dict:
        """The next event of this type, skipping others."""
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError(f"no {kind} event")
            event = self.recv(left)
            if event.get("type") == kind:
                return event

    def close(self) -> None:
        try:
            self._frame(0x8, struct.pack("!H", 1000))
        finally:
            self.sock.close()


def open_socket(token: str) -> WebSocket:
    ws = WebSocket(GW.replace("http", "ws", 1) + "/ws")
    ws.send({"type": "auth", "token": token})
    ready = ws.recv()
    if ready.get("type") != "ready":
        raise RuntimeError(f"expected ready, got {ready}")
    return ws


def check(ok: bool, what: str) -> None:
    print(f"   {'ok ' if ok else 'FAIL'} {what}")
    if not ok:
        sys.exit(1)


def main() -> None:
    email = f"smoke-{int(time.time())}@example.com"
    password = "smoke-test-pass"  # noqa: S105  (throwaway test account)

    print(f"1. register {email}")
    status, _, tokens = call(
        "POST",
        "/auth/register",
        {"email": email, "password": password, "display_name": "Smoke", "device_name": "smoke"},
    )
    check(status == 201, f"201 Created (got {status})")
    auth = {"Authorization": f"Bearer {tokens['access_token']}"}

    print("2. /auth/me with a request id")
    status, headers, me = call("GET", "/auth/me", headers={**auth, "X-Request-ID": "smoke-trace"})
    check(status == 200 and me["email"] == email, "returns the new user")
    check(headers.get("X-Request-ID") == "smoke-trace", "request id echoed back")

    print("3. refresh rotates the token")
    status, _, second = call("POST", "/auth/refresh", {"refresh_token": tokens["refresh_token"]})
    check(status == 200 and second["refresh_token"] != tokens["refresh_token"], "new token issued")

    print("4. replaying the old refresh token is caught")
    status, _, body = call("POST", "/auth/refresh", {"refresh_token": tokens["refresh_token"]})
    check(status == 401 and body["detail"] == "refresh_token_reused", "refresh_token_reused")
    status, _, _ = call(
        "GET", "/auth/me", headers={"Authorization": f"Bearer {second['access_token']}"}
    )
    check(status == 401, "and the device's live access token is dead too")

    print("5. verification email reached Mailpit")
    query = urllib.parse.quote(f'to:"{email}"')
    found = 0
    for _ in range(20):
        try:
            with urllib.request.urlopen(f"{MAIL}/api/v1/search?query={query}", timeout=5) as r:
                found = json.load(r).get("messages_count", 0)
        except OSError:
            pass
        if found:
            break
        time.sleep(0.25)
    check(found > 0, f"see it at {MAIL}")

    print(f"6. CORS lets the web app ({WEB_ORIGIN}) send cookies")
    status, headers, _ = call(
        "OPTIONS",
        "/auth/refresh",
        headers={
            "Origin": WEB_ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type,x-token-transport",
        },
    )
    check(headers.get("Access-Control-Allow-Origin") == WEB_ORIGIN, "origin allowed")
    check(headers.get("Access-Control-Allow-Credentials") == "true", "credentials allowed")

    chat_steps()

    print("10. login rate limit (10/min per IP, shared by both auth replicas)")
    codes = [
        call("POST", "/auth/login", {"email": "nobody@example.com", "password": "x"})[0]
        for _ in range(12)
    ]
    print("   " + " ".join(map(str, codes)))
    check(set(codes) <= {401, 429} and 429 in codes, "401s, then 429 once the bucket is empty")

    print("\nSmoke test passed.")


def chat_steps() -> None:
    def person(name: str) -> tuple[str, dict, str]:
        email = f"smoke-{name.lower()}-{uuid.uuid4().hex[:8]}@example.com"
        status, _, tokens = call(
            "POST",
            "/auth/register",
            {"email": email, "password": "smoke-test-pass", "display_name": name},
        )
        check(status == 201, f"{name} signed up")
        return email, {"Authorization": f"Bearer {tokens['access_token']}"}, tokens["access_token"]

    print("7. two people open a chat")
    _, asha, asha_token = person("Asha")
    ben_email, ben, ben_token = person("Ben")
    status, _, found = call(
        "GET", f"/auth/users/lookup?email={urllib.parse.quote(ben_email)}", headers=asha
    )
    check(status == 200 and found["display_name"] == "Ben", "Asha finds Ben by email")
    ben_ws, asha_ws = open_socket(ben_token), open_socket(asha_token)
    check(True, "both have a live socket through Kong -> ws-gateway")
    status, _, conv = call("POST", "/chat/conversations", {"peer_id": found["id"]}, headers=asha)
    check(status == 201, "conversation created")
    event = ben_ws.wait_for("conversation.created")
    check(event["conversation_id"] == conv["id"], "Ben's socket hears about it")

    print("8. a message arrives live (chat-svc -> Kafka -> chat-fanout -> Redis -> ws-gateway)")
    sent_at = time.monotonic()
    status, _, msg = call(
        "POST",
        f"/chat/conversations/{conv['id']}/messages",
        {"client_msg_id": uuid.uuid4().hex, "body": "hi Ben 👋"},
        headers=asha,
    )
    check(status == 201 and msg["seq"] == 1, "sent, seq 1 (one grey tick)")
    event = ben_ws.wait_for("message.created")
    ms = round((time.monotonic() - sent_at) * 1000)
    check(event["message"]["body"] == "hi Ben 👋", f"Ben's socket got it in {ms} ms")

    print("9. read receipt goes back to the sender")
    status, _, receipt = call(
        "POST",
        f"/chat/conversations/{conv['id']}/receipts",
        {"status": "read", "up_to": 1},
        headers=ben,
    )
    check(status == 200 and receipt["read_seq"] == 1, "Ben marks it read")
    deadline = time.monotonic() + 10
    while True:
        event = asha_ws.wait_for("receipt.updated", timeout=max(0.1, deadline - time.monotonic()))
        if event["receipt"]["user_id"] == found["id"] and event["receipt"]["read_seq"] == 1:
            break
    check(True, "Asha's socket sees Ben read it (blue ticks)")
    status, _, convs = call("GET", "/chat/conversations", headers=ben)
    check(status == 200 and convs[0]["unread"] == 0, "Ben's unread count is back to 0")
    ben_ws.close()
    asha_ws.close()


if __name__ == "__main__":
    main()
