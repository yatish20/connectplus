"""Phase 0 hardening: cookie transport, instant revocation, email links, cleanup."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from auth_svc.main import purge_once
from auth_svc.models import RefreshToken
from tests.conftest import new_user_payload
from tests.test_auth import bearer, register

COOKIE = {"X-Token-Transport": "cookie"}


# ---------- refresh token in an httpOnly cookie ----------


async def test_cookie_mode_hides_the_refresh_token_from_the_body(client):
    resp = await client.post("/auth/register", json=new_user_payload(), headers=COOKIE)
    assert resp.status_code == 201
    assert resp.json()["refresh_token"] is None

    set_cookie = resp.headers["set-cookie"].lower()
    assert "cp_refresh=" in set_cookie
    assert "httponly" in set_cookie
    assert "samesite=strict" in set_cookie
    assert "path=/auth" in set_cookie


async def test_cookie_refresh_rotates_and_needs_the_header(client):
    await client.post("/auth/register", json=new_user_payload(), headers=COOKIE)
    old = client.cookies["cp_refresh"]

    # Without the header the cookie is ignored: a cross-site form can't use it.
    assert (await client.post("/auth/refresh")).status_code == 401

    ok = await client.post("/auth/refresh", headers=COOKIE)
    assert ok.status_code == 200
    assert client.cookies["cp_refresh"] != old
    assert (await client.get("/auth/me", headers=bearer(ok.json()))).status_code == 200


async def test_cookie_logout_clears_the_cookie(client):
    await client.post("/auth/register", json=new_user_payload(), headers=COOKIE)
    out = await client.post("/auth/logout", headers=COOKIE)
    assert out.status_code == 204
    assert "cp_refresh" not in client.cookies
    assert (await client.post("/auth/refresh", headers=COOKIE)).status_code == 401


# ---------- revocation reaches live access tokens at once ----------


async def test_revoked_device_access_token_dies_immediately(client):
    data, phone = await register(client)
    laptop = (
        await client.post(
            "/auth/login", json={"email": data["email"], "password": data["password"]}
        )
    ).json()
    assert (await client.get("/auth/me", headers=bearer(laptop))).status_code == 200

    await client.delete(f"/auth/devices/{laptop['device_id']}", headers=bearer(phone))

    # Before: the laptop's JWT kept working for up to 15 minutes. Now: refused at once.
    me = await client.get("/auth/me", headers=bearer(laptop))
    assert me.status_code == 401
    assert me.json()["detail"] == "device_revoked"
    assert (await client.get("/auth/me", headers=bearer(phone))).status_code == 200


async def test_logout_kills_the_access_token_too(client):
    _, tokens = await register(client)
    await client.post("/auth/logout", json={"refresh_token": tokens["refresh_token"]})
    assert (await client.get("/auth/me", headers=bearer(tokens))).status_code == 401


async def test_refresh_reuse_kills_the_access_token_too(client):
    _, first = await register(client)
    await client.post("/auth/refresh", json={"refresh_token": first["refresh_token"]})
    await client.post("/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert (await client.get("/auth/me", headers=bearer(first))).status_code == 401


# ---------- email verification ----------


async def test_signup_sends_a_verification_link_that_verifies(client, mailer):
    data, tokens = await register(client)
    assert (await client.get("/auth/me", headers=bearer(tokens))).json()[
        "email_verified_at"
    ] is None

    token = mailer.link(data["email"], "/verify-email")
    assert (await client.post("/auth/email/verify", json={"token": token})).status_code == 204
    # Clicking twice is harmless.
    assert (await client.post("/auth/email/verify", json={"token": token})).status_code == 204

    me = (await client.get("/auth/me", headers=bearer(tokens))).json()
    assert me["email_verified_at"] is not None


async def test_verification_rejects_tampered_and_wrong_type_tokens(client, mailer):
    data, tokens = await register(client)
    token = mailer.link(data["email"], "/verify-email")
    bad = await client.post("/auth/email/verify", json={"token": token[:-4] + "AAAA"})
    assert bad.status_code == 400
    # An access token is signed with the same key but is the wrong type.
    wrong = await client.post("/auth/email/verify", json={"token": tokens["access_token"]})
    assert wrong.status_code == 400


async def test_resend_verification(client, mailer):
    data, tokens = await register(client)
    mailer.outbox.clear()
    resp = await client.post("/auth/email/verify/resend", headers=bearer(tokens))
    assert resp.status_code == 202
    assert len(mailer.outbox) == 1


# ---------- password reset ----------


async def test_forgot_password_gives_the_same_answer_for_unknown_emails(client, mailer):
    data, _ = await register(client)
    mailer.outbox.clear()
    known = await client.post("/auth/password/forgot", json={"email": data["email"]})
    unknown = await client.post("/auth/password/forgot", json={"email": "ghost@example.com"})
    assert known.status_code == unknown.status_code == 202
    assert known.json() == unknown.json()
    assert [m["to"] for m in mailer.outbox] == [data["email"]]


async def test_reset_password_changes_it_once_and_signs_out_everywhere(client, mailer):
    data, tokens = await register(client)
    await client.post("/auth/password/forgot", json={"email": data["email"]})
    token = mailer.link(data["email"], "/reset-password")

    body = {"token": token, "new_password": "a brand new password"}
    assert (await client.post("/auth/password/reset", json=body)).status_code == 204

    # The link works only once: the password fingerprint inside it no longer matches.
    again = await client.post("/auth/password/reset", json=body)
    assert again.status_code == 400

    # Every old session is gone, access token included.
    assert (await client.get("/auth/me", headers=bearer(tokens))).status_code == 401
    old_rt = {"refresh_token": tokens["refresh_token"]}
    assert (await client.post("/auth/refresh", json=old_rt)).status_code == 401

    old = await client.post(
        "/auth/login", json={"email": data["email"], "password": data["password"]}
    )
    assert old.status_code == 401
    new = await client.post(
        "/auth/login", json={"email": data["email"], "password": "a brand new password"}
    )
    assert new.status_code == 200


# ---------- housekeeping ----------


async def test_purge_deletes_only_expired_refresh_tokens(app, client, redis):
    _, tokens = await register(client)
    async with app.state.sessionmaker() as session:
        live = (await session.scalars(select(RefreshToken))).all()
        assert len(live) == 1
        session.add(
            RefreshToken(
                token_hash=uuid.uuid4().hex,
                family_id=uuid.uuid4(),
                user_id=live[0].user_id,
                device_id=live[0].device_id,
                expires_at=datetime.now(UTC) - timedelta(days=1),
            )
        )
        await session.commit()

    assert await purge_once(app, lock_ttl_s=60) == 1
    # A second replica in the same round finds the lock taken and does nothing.
    assert await purge_once(app, lock_ttl_s=60) is None

    refreshed = await client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert refreshed.status_code == 200


async def test_find_people_by_email_and_id(client):
    _, a = await register(client, display_name="Asha")
    ben, b = await register(client, display_name="Ben")

    r = await client.get(
        "/auth/users/lookup", params={"email": ben["email"].upper()}, headers=bearer(a)
    )
    assert r.status_code == 200
    assert r.json()["display_name"] == "Ben"
    assert "email" not in r.json()  # other people never see your email
    ben_id = r.json()["id"]

    r = await client.get(
        "/auth/users/lookup", params={"email": "nobody@example.com"}, headers=bearer(a)
    )
    assert r.status_code == 404

    me = (await client.get("/auth/me", headers=bearer(a))).json()["id"]
    r = await client.get("/auth/users", params={"ids": [me, ben_id]}, headers=bearer(b))
    assert sorted(u["display_name"] for u in r.json()) == ["Asha", "Ben"]

    assert (
        await client.get("/auth/users/lookup", params={"email": ben["email"]})
    ).status_code == 401
