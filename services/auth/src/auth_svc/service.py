"""Auth business logic, kept free of HTTP details so it is easy to test and reuse."""

import logging
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from auth_svc import security
from auth_svc.models import Device, RefreshToken, User
from auth_svc.schemas import DeviceInfo, LoginIn, RegisterIn, TokenPair
from auth_svc.settings import Settings

log = logging.getLogger("auth.service")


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


async def register(session: AsyncSession, settings: Settings, data: RegisterIn) -> TokenPair:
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
    return tokens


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


async def _revoke_family(session: AsyncSession, family_id: uuid.UUID) -> None:
    await session.execute(
        update(RefreshToken).where(RefreshToken.family_id == family_id).values(revoked=True)
    )


async def refresh(session: AsyncSession, settings: Settings, raw_token: str) -> TokenPair:
    row = await session.scalar(
        select(RefreshToken)
        .where(RefreshToken.token_hash == security.hash_refresh_token(raw_token))
        .with_for_update()  # serialise concurrent refreshes of the same token
    )
    if row is None:
        raise _unauthorized("invalid_refresh_token")

    if row.revoked or row.used_at is not None:
        # Reuse detected: someone holds a copy of an old token. Kill the whole chain.
        await _revoke_family(session, row.family_id)
        await session.execute(update(Device).where(Device.id == row.device_id).values(revoked=True))
        await session.commit()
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


async def logout(session: AsyncSession, raw_token: str) -> None:
    row = await session.scalar(
        select(RefreshToken).where(
            RefreshToken.token_hash == security.hash_refresh_token(raw_token)
        )
    )
    if row is None:
        return  # logging out twice is fine
    await _revoke_family(session, row.family_id)
    await session.execute(update(Device).where(Device.id == row.device_id).values(revoked=True))
    await session.commit()


async def list_devices(session: AsyncSession, user_id: uuid.UUID) -> list[Device]:
    result = await session.scalars(
        select(Device)
        .where(Device.user_id == user_id, Device.revoked.is_(False))
        .order_by(Device.last_seen_at.desc())
    )
    return list(result)


async def revoke_device(session: AsyncSession, user_id: uuid.UUID, device_id: uuid.UUID) -> None:
    device = await session.get(Device, device_id)
    if device is None or device.user_id != user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "device_not_found")
    device.revoked = True
    await session.execute(
        update(RefreshToken).where(RefreshToken.device_id == device_id).values(revoked=True)
    )
    await session.commit()
