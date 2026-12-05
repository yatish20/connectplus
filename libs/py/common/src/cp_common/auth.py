"""Access-token verification that any service can depend on.

Usage in a route:
    @router.get("/things")
    async def things(user: AuthUser = Depends(current_user(settings))): ...
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from cp_common.config import BaseServiceSettings

_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AuthUser:
    user_id: uuid.UUID
    device_id: uuid.UUID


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
    return AuthUser(user_id=uuid.UUID(claims["sub"]), device_id=uuid.UUID(claims["did"]))


def current_user(settings: BaseServiceSettings) -> Callable[..., AuthUser]:
    def _dep(creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> AuthUser:
        if creds is None or creds.scheme.lower() != "bearer":
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "missing_token",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return decode_access_token(creds.credentials, settings)

    return _dep
