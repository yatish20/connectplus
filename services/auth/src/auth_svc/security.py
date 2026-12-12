import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

from auth_svc.settings import Settings

_hasher = PasswordHasher()  # Argon2id with the library's recommended parameters

# Verifying against this when the email is unknown keeps login time the same
# whether or not the account exists, so timing can't reveal registered emails.
_DUMMY_HASH = _hasher.hash("timing-equaliser")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerifyMismatchError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    return _hasher.check_needs_rehash(password_hash)


def create_access_token(settings: Settings, user_id: uuid.UUID, device_id: uuid.UUID) -> str:
    now = datetime.now(UTC)
    claims = {
        "iss": settings.jwt_issuer,
        "sub": str(user_id),
        "did": str(device_id),
        "typ": "access",
        "iat": now,
        "exp": now + timedelta(seconds=settings.access_token_ttl_s),
        "jti": str(uuid.uuid4()),
    }
    return jwt.encode(claims, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def new_refresh_token() -> tuple[str, str]:
    """Returns (token for the client, hash for the database)."""
    token = secrets.token_urlsafe(32)
    return token, hash_refresh_token(token)


def hash_refresh_token(token: str) -> str:
    # A fast hash is fine here: the token is 256 random bits, not a guessable password.
    return hashlib.sha256(token.encode()).hexdigest()


# ---------- one-time email links (verify email, reset password) ----------
# These are signed JWTs like access tokens, but with a different `typ`, so one can
# never be used in place of the other (cp_common only accepts typ="access").
VERIFY_EMAIL = "verify_email"
RESET_PASSWORD = "reset_password"  # noqa: S105  (a token type, not a password)


class InvalidLinkToken(Exception):
    pass


def password_fingerprint(password_hash: str) -> str:
    """Changes whenever the password changes (Argon2 salts every hash), so a reset
    link stops working once it has been used: no table of used links needed."""
    return hashlib.sha256(password_hash.encode()).hexdigest()[:16]


def create_link_token(
    settings: Settings, purpose: str, user_id: uuid.UUID, ttl_s: int, **claims: str
) -> str:
    now = datetime.now(UTC)
    payload = {
        "iss": settings.jwt_issuer,
        "sub": str(user_id),
        "typ": purpose,
        "iat": now,
        "exp": now + timedelta(seconds=ttl_s),
        **claims,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_link_token(settings: Settings, token: str, purpose: str) -> dict:
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            issuer=settings.jwt_issuer,
            options={"require": ["exp", "sub", "typ"]},
        )
    except jwt.PyJWTError as exc:
        raise InvalidLinkToken from exc
    if claims["typ"] != purpose:
        raise InvalidLinkToken
    return claims
