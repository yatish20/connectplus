"""Auth business logic, kept free of HTTP details so it is easy to test and reuse."""

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from redis.asyncio import Redis
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from auth_svc import security
from auth_svc.models import Device, RefreshToken, User
from auth_svc.schemas import DeviceInfo, LoginIn, RegisterIn, TokenPair
from auth_svc.settings import Settings
from cp_common import mark_devices_revoked

log = logging.getLogger("auth.service")


@dataclass(frozen=True)
class Email:
    """An email to send once the request has finished (see mailer.py)."""

    to: str
    subject: str
    body: str


def _aware(dt: datetime) -> datetime:
    # SQLite (used in tests) drops tzinfo; Postgres keeps it.
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_401_UNAUTHORIZED, detail)


async def _issue_tokens(
    session: AsyncSession,
    settings: Settings,
    user_id: uuid.UUID,
    device_id: uuid.UUID,
    family_id: uuid.UUID | None = None,
) -> TokenPair:
    raw, hashed = security.new_refresh_token()
    session.add(
        RefreshToken(
            token_hash=hashed,
            family_id=family_id or uuid.uuid4(),
            user_id=user_id,
            device_id=device_id,
            expires_at=datetime.now(UTC) + timedelta(seconds=settings.refresh_token_ttl_s),
        )
    )
    return TokenPair(
        access_token=security.create_access_token(settings, user_id, device_id),
        refresh_token=raw,
        expires_in=settings.access_token_ttl_s,
        device_id=device_id,
    )


async def _new_device(session: AsyncSession, user: User, info: DeviceInfo) -> Device:
    device = Device(user_id=user.id, name=info.device_name, platform=info.platform)
    session.add(device)
    await session.flush()
    return device


async def _kill_devices(
    session: AsyncSession, settings: Settings, redis: Redis, device_ids: list[uuid.UUID]
) -> None:
    """Revoke devices everywhere: their refresh tokens in Postgres (no new access
    tokens) and their live access tokens through Redis (current ones stop now).
    Commits, because the Redis write must only happen once the revocation is durable."""
    if not device_ids:
        await session.commit()
        return
    await session.execute(update(Device).where(Device.id.in_(device_ids)).values(revoked=True))
    await session.execute(
        update(RefreshToken).where(RefreshToken.device_id.in_(device_ids)).values(revoked=True)
    )
    await session.commit()
    try:
        await mark_devices_revoked(redis, device_ids, settings.access_token_ttl_s)
    except Exception:
        # The database revocation stands; access tokens just live out their 15 minutes.
        log.exception("revocation_not_broadcast")


# ---------- sign-up, login, refresh, logout ----------


async def register(
    session: AsyncSession, settings: Settings, data: RegisterIn
) -> tuple[User, TokenPair]:
    email = data.email.lower()
    if await session.scalar(select(User.id).where(User.email == email)):
        raise HTTPException(status.HTTP_409_CONFLICT, "email_taken")

    user = User(
        email=email,
        display_name=data.display_name.strip(),
        password_hash=security.hash_password(data.password),
    )
    session.add(user)
    try:
        await session.flush()
    except IntegrityError:
        # Two sign-ups with the same email raced past the check above.
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "email_taken") from None

    device = await _new_device(session, user, data)
    tokens = await _issue_tokens(session, settings, user.id, device.id)
    await session.commit()
    log.info("user_registered", extra={"extra_fields": {"user_id": str(user.id)}})
    return user, tokens


async def login(session: AsyncSession, settings: Settings, data: LoginIn) -> TokenPair:
    user = await session.scalar(select(User).where(User.email == data.email.lower()))
    if not security.verify_password(user.password_hash if user else None, data.password):
        raise _unauthorized("invalid_credentials")
    assert user is not None

    if security.needs_rehash(user.password_hash):
        user.password_hash = security.hash_password(data.password)

    device = await _new_device(session, user, data)
    tokens = await _issue_tokens(session, settings, user.id, device.id)
    await session.commit()
    return tokens


async def refresh(
    session: AsyncSession, settings: Settings, redis: Redis, raw_token: str
) -> TokenPair:
    row = await session.scalar(
        select(RefreshToken)
        .where(RefreshToken.token_hash == security.hash_refresh_token(raw_token))
        .with_for_update()  # serialise concurrent refreshes of the same token
    )
    if row is None:
        raise _unauthorized("invalid_refresh_token")

    if row.revoked or row.used_at is not None:
        # Reuse detected: someone holds a copy of an old token. Kill the whole chain,
        # and the device's live access token with it.
        await session.execute(
            update(RefreshToken).where(RefreshToken.family_id == row.family_id).values(revoked=True)
        )
        await _kill_devices(session, settings, redis, [row.device_id])
        log.warning(
            "refresh_token_reuse",
            extra={"extra_fields": {"user_id": str(row.user_id), "family": str(row.family_id)}},
        )
        raise _unauthorized("refresh_token_reused")

    now = datetime.now(UTC)
    if _aware(row.expires_at) <= now:
        raise _unauthorized("refresh_token_expired")

    device = await session.get(Device, row.device_id)
    if device is None or device.revoked:
        raise _unauthorized("device_revoked")

    row.used_at = now
    device.last_seen_at = now
    tokens = await _issue_tokens(session, settings, row.user_id, row.device_id, row.family_id)
    await session.commit()
    return tokens


async def logout(session: AsyncSession, settings: Settings, redis: Redis, raw_token: str) -> None:
    row = await session.scalar(
        select(RefreshToken).where(
            RefreshToken.token_hash == security.hash_refresh_token(raw_token)
        )
    )
    if row is None:
        return  # logging out twice is fine
    await _kill_devices(session, settings, redis, [row.device_id])


# ---------- devices ----------


async def list_devices(session: AsyncSession, user_id: uuid.UUID) -> list[Device]:
    result = await session.scalars(
        select(Device)
        .where(Device.user_id == user_id, Device.revoked.is_(False))
        .order_by(Device.last_seen_at.desc())
    )
    return list(result)


async def revoke_device(
    session: AsyncSession,
    settings: Settings,
    redis: Redis,
    user_id: uuid.UUID,
    device_id: uuid.UUID,
) -> None:
    device = await session.get(Device, device_id)
    if device is None or device.user_id != user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "device_not_found")
    await _kill_devices(session, settings, redis, [device_id])


# ---------- finding people ----------


async def find_user_by_email(session: AsyncSession, email: str) -> User | None:
    return await session.scalar(select(User).where(User.email == email.strip().lower()))


async def users_by_id(session: AsyncSession, ids: list[uuid.UUID]) -> list[User]:
    if not ids:
        return []
    return list(await session.scalars(select(User).where(User.id.in_(set(ids)))))


# ---------- email verification ----------


def verification_email(settings: Settings, user: User) -> Email:
    token = security.create_link_token(
        settings,
        security.VERIFY_EMAIL,
        user.id,
        settings.verify_email_ttl_s,
        email=user.email,
    )
    return Email(
        to=user.email,
        subject="Confirm your ConnectPlus email",
        body=(
            f"Hi {user.display_name},\n\n"
            f"Tap the link to confirm this is your email:\n"
            f"{settings.web_url}/verify-email?token={token}\n\n"
            "The link works for 24 hours. If you didn't sign up, ignore this email."
        ),
    )


async def resend_verification(
    session: AsyncSession, settings: Settings, user_id: uuid.UUID
) -> Email | None:
    user = await session.get(User, user_id)
    if user is None or user.email_verified_at is not None:
        return None
    return verification_email(settings, user)


async def verify_email(session: AsyncSession, settings: Settings, token: str) -> None:
    try:
        claims = security.decode_link_token(settings, token, security.VERIFY_EMAIL)
    except security.InvalidLinkToken:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid_link") from None
    user = await session.get(User, uuid.UUID(claims["sub"]))
    # The email claim guards against a link for an address the user has since changed.
    if user is None or user.email != claims.get("email"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid_link")
    if user.email_verified_at is None:  # clicking twice is fine
        user.email_verified_at = datetime.now(UTC)
        await session.commit()


# ---------- password reset ----------


async def forgot_password(session: AsyncSession, settings: Settings, email: str) -> Email | None:
    """Returns the reset email to send, or None for an unknown address. The HTTP
    response is the same either way, so nobody can probe which emails have accounts."""
    user = await session.scalar(select(User).where(User.email == email.lower()))
    if user is None:
        return None
    token = security.create_link_token(
        settings,
        security.RESET_PASSWORD,
        user.id,
        settings.reset_password_ttl_s,
        pwd=security.password_fingerprint(user.password_hash),
    )
    return Email(
        to=user.email,
        subject="Reset your ConnectPlus password",
        body=(
            f"Hi {user.display_name},\n\n"
            f"Someone asked to reset your password. If it was you, use this link:\n"
            f"{settings.web_url}/reset-password?token={token}\n\n"
            "It works once, for 30 minutes. If it wasn't you, ignore this email: "
            "your password stays the same."
        ),
    )


async def reset_password(
    session: AsyncSession, settings: Settings, redis: Redis, token: str, new_password: str
) -> None:
    try:
        claims = security.decode_link_token(settings, token, security.RESET_PASSWORD)
    except security.InvalidLinkToken:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid_link") from None
    user = await session.get(User, uuid.UUID(claims["sub"]))
    if user is None or claims.get("pwd") != security.password_fingerprint(user.password_hash):
        # Wrong user, or the password already changed since the link was sent.
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid_link")

    user.password_hash = security.hash_password(new_password)
    # Whoever had the old password may be signed in somewhere: sign out every device.
    device_ids = list(
        await session.scalars(
            select(Device.id).where(Device.user_id == user.id, Device.revoked.is_(False))
        )
    )
    await _kill_devices(session, settings, redis, device_ids)
    log.info("password_reset", extra={"extra_fields": {"user_id": str(user.id)}})


# ---------- housekeeping ----------


async def purge_expired_refresh_tokens(session: AsyncSession) -> int:
    """Delete refresh tokens past their expiry. Used tokens are kept until then on
    purpose: reuse detection needs them to recognise a replayed old token."""
    result = await session.execute(
        delete(RefreshToken).where(RefreshToken.expires_at < datetime.now(UTC))
    )
    await session.commit()
    return result.rowcount or 0
