"""Access-token verification that any service can depend on.

Usage in a route:
    @router.get("/things")
    async def things(user: AuthUser = Depends(current_user(settings))): ...

Access tokens are JWTs: any service can check them without calling auth-svc, which
keeps auth-svc off the hot path. The catch is that a JWT stays valid until it expires.
To kill one early (device signed out, password reset), auth-svc writes a short-lived
"revoked-device" key to Redis and this dependency checks it on every request.
"""

import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis

from cp_common.config import BaseServiceSettings

_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AuthUser:
    user_id: uuid.UUID
    device_id: uuid.UUID
    expires_at: int | None = None  # unix seconds; long-lived sockets close at this time


def revoked_device_key(device_id: uuid.UUID) -> str:
    return f"revoked-device:{device_id}"


async def mark_devices_revoked(redis: Redis, device_ids: Iterable[uuid.UUID], ttl_s: int) -> None:
    """Make every access token of these devices fail right away.

    The key only has to outlive the longest-lived access token (`ttl_s`); after that
    the tokens have expired on their own and the key would be dead weight."""
    ids = list(device_ids)
    if not ids:
        return
    async with redis.pipeline(transaction=False) as pipe:
        for did in ids:
            pipe.set(revoked_device_key(did), "1", ex=ttl_s)
        await pipe.execute()


def decode_access_token(token: str, settings: BaseServiceSettings) -> AuthUser:
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            issuer=settings.jwt_issuer,
            options={"require": ["exp", "iat", "sub", "iss"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "token_expired") from exc
    except jwt.PyJWTError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid_token") from exc
    if claims.get("typ") != "access":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid_token")
    return AuthUser(
        user_id=uuid.UUID(claims["sub"]),
        device_id=uuid.UUID(claims["did"]),
        expires_at=int(claims["exp"]),
    )


async def is_device_revoked(redis: Redis | None, device_id: uuid.UUID) -> bool:
    if redis is None:
        return False
    try:
        return bool(await redis.exists(revoked_device_key(device_id)))
    except Exception:
        # Fail open: a Redis outage should not sign every user out. The token is
        # still signed and unexpired, so the worst case is the old 15-minute window.
        return False


def current_user(settings: BaseServiceSettings) -> Callable[..., Awaitable[AuthUser]]:
    async def _dep(
        request: Request,
        creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    ) -> AuthUser:
        if creds is None or creds.scheme.lower() != "bearer":
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "missing_token",
                headers={"WWW-Authenticate": "Bearer"},
            )
        user = decode_access_token(creds.credentials, settings)
        if await is_device_revoked(getattr(request.app.state, "redis", None), user.device_id):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "device_revoked")
        return user

    return _dep
