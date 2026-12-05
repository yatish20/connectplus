import uuid

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from auth_svc import service
from auth_svc.db import get_session
from auth_svc.models import User
from auth_svc.schemas import DeviceOut, LoginIn, RefreshIn, RegisterIn, TokenPair, UserOut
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


def _settings() -> Settings:
    return settings


@router.post(
    "/register",
    response_model=TokenPair,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(register_limit)],
)
async def register(
    data: RegisterIn,
    session: AsyncSession = Depends(get_session),
    cfg: Settings = Depends(_settings),
) -> TokenPair:
    return await service.register(session, cfg, data)


@router.post("/login", response_model=TokenPair, dependencies=[Depends(login_limit)])
async def login(
    data: LoginIn,
    session: AsyncSession = Depends(get_session),
    cfg: Settings = Depends(_settings),
) -> TokenPair:
    return await service.login(session, cfg, data)


@router.post("/refresh", response_model=TokenPair, dependencies=[Depends(refresh_limit)])
async def refresh(
    data: RefreshIn,
    session: AsyncSession = Depends(get_session),
    cfg: Settings = Depends(_settings),
) -> TokenPair:
    return await service.refresh(session, cfg, data.refresh_token)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(data: RefreshIn, session: AsyncSession = Depends(get_session)) -> Response:
    await service.logout(session, data.refresh_token)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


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
) -> Response:
    await service.revoke_device(session, who.user_id, device_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
