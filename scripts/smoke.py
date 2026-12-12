"""End-to-end check of the running stack, through the Kong gateway.

    python scripts/dev.py smoke

Uses only the standard library, so it runs anywhere Python does. Each step prints
what it proves. Exits non-zero on the first failure.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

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

    print("7. login rate limit (10/min per IP, shared by both auth replicas)")
    codes = [
        call("POST", "/auth/login", {"email": "nobody@example.com", "password": "x"})[0]
        for _ in range(12)
    ]
    print("   " + " ".join(map(str, codes)))
    check(set(codes) <= {401, 429} and 429 in codes, "401s, then 429 once the bucket is empty")

    print("\nSmoke test passed.")


if __name__ == "__main__":
    main()
