from tests.conftest import new_user_payload


async def register(client, **overrides):
    data = new_user_payload(**overrides)
    resp = await client.post("/auth/register", json=data)
    assert resp.status_code == 201, resp.text
    return data, resp.json()


def bearer(tokens) -> dict:
    return {"Authorization": f"Bearer {tokens['access_token']}"}


async def test_register_returns_tokens_and_me_works(client):
    data, tokens = await register(client)
    assert tokens["token_type"] == "bearer"
    assert tokens["expires_in"] == 900

    me = await client.get("/auth/me", headers=bearer(tokens))
    assert me.status_code == 200
    assert me.json()["email"] == data["email"]
    assert "password_hash" not in me.json()


async def test_duplicate_email_is_rejected_case_insensitively(client):
    data, _ = await register(client)
    resp = await client.post("/auth/register", json=new_user_payload(email=data["email"].upper()))
    assert resp.status_code == 409
    assert resp.json()["detail"] == "email_taken"


async def test_short_password_is_rejected(client):
    resp = await client.post("/auth/register", json=new_user_payload(password="short"))
    assert resp.status_code == 422


async def test_login_success_and_wrong_password(client):
    data, _ = await register(client)
    ok = await client.post(
        "/auth/login", json={"email": data["email"], "password": data["password"]}
    )
    assert ok.status_code == 200

    bad = await client.post("/auth/login", json={"email": data["email"], "password": "nope"})
    assert bad.status_code == 401
    unknown = await client.post(
        "/auth/login", json={"email": "ghost@example.com", "password": "whatever"}
    )
    assert unknown.status_code == 401
    # Same error for both, so attackers can't tell which emails exist.
    assert bad.json() == unknown.json()


async def test_refresh_rotates_the_token(client):
    _, tokens = await register(client)
    resp = await client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert resp.status_code == 200
    new = resp.json()
    assert new["refresh_token"] != tokens["refresh_token"]
    assert new["device_id"] == tokens["device_id"]
    assert (await client.get("/auth/me", headers=bearer(new))).status_code == 200


async def test_refresh_token_reuse_revokes_the_whole_family(client):
    _, first = await register(client)
    second = (
        await client.post("/auth/refresh", json={"refresh_token": first["refresh_token"]})
    ).json()

    # An attacker replays the first (already used) token.
    replay = await client.post("/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert replay.status_code == 401
    assert replay.json()["detail"] == "refresh_token_reused"

    # The legitimate holder's newer token is now dead too.
    after = await client.post("/auth/refresh", json={"refresh_token": second["refresh_token"]})
    assert after.status_code == 401


async def test_logout_kills_refresh(client):
    _, tokens = await register(client)
    out = await client.post("/auth/logout", json={"refresh_token": tokens["refresh_token"]})
    assert out.status_code == 204
    resp = await client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert resp.status_code == 401


async def test_devices_list_and_revoke(client):
    data, phone = await register(client)
    laptop = (
        await client.post(
            "/auth/login",
            json={
                "email": data["email"],
                "password": data["password"],
                "device_name": "MacBook",
                "platform": "web",
            },
        )
    ).json()

    listed = (await client.get("/auth/devices", headers=bearer(phone))).json()
    assert {d["name"] for d in listed} == {"Pixel 9", "MacBook"}
    assert [d["current"] for d in listed if d["name"] == "Pixel 9"] == [True]

    # Sign the laptop out from the phone.
    resp = await client.delete(f"/auth/devices/{laptop['device_id']}", headers=bearer(phone))
    assert resp.status_code == 204
    dead = await client.post("/auth/refresh", json={"refresh_token": laptop["refresh_token"]})
    assert dead.status_code == 401


async def test_cannot_revoke_someone_elses_device(client):
    _, alice = await register(client)
    _, bob = await register(client)
    resp = await client.delete(f"/auth/devices/{bob['device_id']}", headers=bearer(alice))
    assert resp.status_code == 404


async def test_me_requires_a_valid_token(client):
    assert (await client.get("/auth/me")).status_code == 401
    bad = await client.get("/auth/me", headers={"Authorization": "Bearer not.a.jwt"})
    assert bad.status_code == 401


async def test_login_is_rate_limited_per_ip(client):
    headers = {"X-Forwarded-For": "203.0.113.7"}
    body = {"email": "ghost@example.com", "password": "whatever"}
    codes = [
        (await client.post("/auth/login", json=body, headers=headers)).status_code
        for _ in range(11)
    ]
    assert codes[:10] == [401] * 10
    assert codes[10] == 429

    blocked = await client.post("/auth/login", json=body, headers=headers)
    assert int(blocked.headers["Retry-After"]) >= 1

    # A different client IP has its own bucket.
    other = await client.post("/auth/login", json=body, headers={"X-Forwarded-For": "198.51.100.2"})
    assert other.status_code == 401


async def test_request_id_is_echoed(client):
    resp = await client.get("/healthz", headers={"X-Request-ID": "abc-123"})
    assert resp.headers["x-request-id"] == "abc-123"
