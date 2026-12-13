import uuid

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Body,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from auth_svc import service
from auth_svc.db import get_session
from auth_svc.mailer import Mailer
from auth_svc.models import User
from auth_svc.schemas import (
    DeviceOut,
    ForgotPasswordIn,
    LinkTokenIn,
    LoginIn,
    PublicUserOut,
    RefreshIn,
    RegisterIn,
    ResetPasswordIn,
    TokenPair,
    UserOut,
)
from auth_svc.settings import Settings, get_settings
from cp_common import AuthUser, client_ip, current_user
from cp_ratelimit import RateLimit

settings = get_settings()
router = APIRouter(prefix="/auth", tags=["auth"])
require_user = current_user(settings)

register_limit = RateLimit(
    "auth-register", per_minute=settings.register_limit_per_min, key=client_ip
)
login_limit = RateLimit("auth-login", per_minute=settings.login_limit_per_min, key=client_ip)
refresh_limit = RateLimit("auth-refresh", per_minute=settings.refresh_limit_per_min, key=client_ip)
email_limit = RateLimit("auth-email", per_minute=settings.email_limit_per_min, key=client_ip)
lookup_limit = RateLimit("auth-lookup", per_minute=settings.lookup_limit_per_min, key=client_ip)

# ---------------------------------------------------------------------------
# Refresh-token transport
#
# Mobile apps keep the refresh token in the OS keychain and send it in the JSON body.
# Browsers have no safe equivalent: anything in localStorage/sessionStorage can be
# read by any script on the page (an XSS bug, a bad npm package). So the web app
# sends `X-Token-Transport: cookie`, and we put the refresh token in a cookie that:
#   - HttpOnly:        page scripts can't read it
#   - SameSite=Strict: other sites can't make the browser send it (CSRF)
#   - Path=/auth:      only sent to auth endpoints, not to every API call
#   - Secure:          https only (off in local dev, which is plain http)
# Requiring the custom header to *use* the cookie is a second CSRF guard: a plain
# cross-site form can't set custom headers.
# ---------------------------------------------------------------------------
TRANSPORT_HEADER = "x-token-transport"


def _settings() -> Settings:
    return settings


def _redis(request: Request) -> Redis:
    return request.app.state.redis


def _mailer(request: Request) -> Mailer:
    return request.app.state.mailer


def _cookie_mode(request: Request) -> bool:
    return request.headers.get(TRANSPORT_HEADER, "").lower() == "cookie"


def _deliver(request: Request, response: Response, tokens: TokenPair, cfg: Settings) -> TokenPair:
    if not _cookie_mode(request):
        return tokens
    response.set_cookie(
        cfg.refresh_cookie_name,
        tokens.refresh_token or "",
        max_age=cfg.refresh_token_ttl_s,
        path="/auth",
        httponly=True,
        secure=cfg.cookie_secure,
        samesite="strict",
    )
    return tokens.model_copy(update={"refresh_token": None})


def _presented_refresh_token(request: Request, data: RefreshIn | None, cfg: Settings) -> str:
    if data and data.refresh_token:
        return data.refresh_token
    if _cookie_mode(request) and (cookie := request.cookies.get(cfg.refresh_cookie_name)):
        return cookie
    raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing_refresh_token")


def _send(background: BackgroundTasks, mailer: Mailer, email: service.Email | None) -> None:
    if email is not None:
        background.add_task(mailer.send, email.to, email.subject, email.body)


# ---------- sign-up, login, refresh, logout ----------


@router.post(
    "/register",
    response_model=TokenPair,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(register_limit)],
)
async def register(
    data: RegisterIn,
    request: Request,
    response: Response,
    background: BackgroundTasks,
    session: AsyncSession = Depends(get_session),
    cfg: Settings = Depends(_settings),
    mailer: Mailer = Depends(_mailer),
) -> TokenPair:
    user, tokens = await service.register(session, cfg, data)
    _send(background, mailer, service.verification_email(cfg, user))
    return _deliver(request, response, tokens, cfg)


@router.post("/login", response_model=TokenPair, dependencies=[Depends(login_limit)])
async def login(
    data: LoginIn,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    cfg: Settings = Depends(_settings),
) -> TokenPair:
    tokens = await service.login(session, cfg, data)
    return _deliver(request, response, tokens, cfg)


@router.post("/refresh", response_model=TokenPair, dependencies=[Depends(refresh_limit)])
async def refresh(
    request: Request,
    response: Response,
    data: RefreshIn | None = Body(default=None),
    session: AsyncSession = Depends(get_session),
    cfg: Settings = Depends(_settings),
    redis: Redis = Depends(_redis),
) -> TokenPair:
    raw = _presented_refresh_token(request, data, cfg)
    tokens = await service.refresh(session, cfg, redis, raw)
    return _deliver(request, response, tokens, cfg)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    data: RefreshIn | None = Body(default=None),
    session: AsyncSession = Depends(get_session),
    cfg: Settings = Depends(_settings),
    redis: Redis = Depends(_redis),
) -> Response:
    try:
        raw = _presented_refresh_token(request, data, cfg)
    except HTTPException:
        raw = None  # nothing to revoke; still clear the cookie below
    if raw:
        await service.logout(session, cfg, redis, raw)
    resp = Response(status_code=status.HTTP_204_NO_CONTENT)
    resp.delete_cookie(cfg.refresh_cookie_name, path="/auth")
    return resp


# ---------- account ----------


@router.get("/me", response_model=UserOut)
async def me(
    who: AuthUser = Depends(require_user), session: AsyncSession = Depends(get_session)
) -> User:
    user = await session.get(User, who.user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "user_not_found")
    return user


@router.get("/devices", response_model=list[DeviceOut])
async def devices(
    who: AuthUser = Depends(require_user), session: AsyncSession = Depends(get_session)
) -> list[DeviceOut]:
    rows = await service.list_devices(session, who.user_id)
    return [
        DeviceOut.model_validate(d).model_copy(update={"current": d.id == who.device_id})
        for d in rows
    ]


@router.delete("/devices/{device_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_device(
    device_id: uuid.UUID,
    who: AuthUser = Depends(require_user),
    session: AsyncSession = Depends(get_session),
    cfg: Settings = Depends(_settings),
    redis: Redis = Depends(_redis),
) -> Response:
    await service.revoke_device(session, cfg, redis, who.user_id, device_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------- finding people ----------


@router.get("/users/lookup", response_model=PublicUserOut, dependencies=[Depends(lookup_limit)])
async def lookup_user(
    email: str = Query(min_length=3, max_length=254),
    who: AuthUser = Depends(require_user),
    session: AsyncSession = Depends(get_session),
) -> User:
    """Find someone by their exact email, to start a chat. Signed-in users only, and
    rate limited, so the endpoint can't be used to sweep for which emails exist."""
    user = await service.find_user_by_email(session, email)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "user_not_found")
    return user


@router.get("/users", response_model=list[PublicUserOut])
async def users_by_id(
    ids: list[uuid.UUID] = Query(max_length=100),
    who: AuthUser = Depends(require_user),
    session: AsyncSession = Depends(get_session),
) -> list[User]:
    """Names for a list of user ids (e.g. everyone in your conversation list)."""
    return await service.users_by_id(session, ids)


# ---------- email verification ----------


@router.post(
    "/email/verify/resend",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(email_limit)],
)
async def resend_verification(
    background: BackgroundTasks,
    who: AuthUser = Depends(require_user),
    session: AsyncSession = Depends(get_session),
    cfg: Settings = Depends(_settings),
    mailer: Mailer = Depends(_mailer),
) -> dict[str, str]:
    _send(background, mailer, await service.resend_verification(session, cfg, who.user_id))
    return {"status": "sent"}


@router.post("/email/verify", status_code=status.HTTP_204_NO_CONTENT)
async def verify_email(
    data: LinkTokenIn,
    session: AsyncSession = Depends(get_session),
    cfg: Settings = Depends(_settings),
) -> Response:
    await service.verify_email(session, cfg, data.token)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------- password reset ----------


@router.post(
    "/password/forgot",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(email_limit)],
)
async def forgot_password(
    data: ForgotPasswordIn,
    background: BackgroundTasks,
    session: AsyncSession = Depends(get_session),
    cfg: Settings = Depends(_settings),
    mailer: Mailer = Depends(_mailer),
) -> dict[str, str]:
    _send(background, mailer, await service.forgot_password(session, cfg, data.email))
    # Same answer whether or not the account exists.
    return {"status": "if_the_account_exists_an_email_is_on_its_way"}


@router.post(
    "/password/reset",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(login_limit)],
)
async def reset_password(
    data: ResetPasswordIn,
    session: AsyncSession = Depends(get_session),
    cfg: Settings = Depends(_settings),
    redis: Redis = Depends(_redis),
) -> Response:
    await service.reset_password(session, cfg, redis, data.token, data.new_password)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
