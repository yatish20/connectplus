import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field

Platform = Literal["web", "ios", "android"]


class DeviceInfo(BaseModel):
    device_name: str = Field(default="Unknown device", min_length=1, max_length=64)
    platform: Platform = "web"


class RegisterIn(DeviceInfo):
    email: EmailStr
    password: str = Field(min_length=10, max_length=128)
    display_name: str = Field(min_length=1, max_length=64)


class LoginIn(DeviceInfo):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class RefreshIn(BaseModel):
    # Mobile apps send the token here. The web app leaves it out: its token rides in
    # an httpOnly cookie instead (see api.py).
    refresh_token: str | None = Field(default=None, min_length=20, max_length=200)


class LinkTokenIn(BaseModel):
    token: str = Field(min_length=20, max_length=1000)


class ForgotPasswordIn(BaseModel):
    email: EmailStr


class ResetPasswordIn(LinkTokenIn):
    new_password: str = Field(min_length=10, max_length=128)


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str | None  # None when it was set as a cookie instead
    token_type: Literal["bearer"] = "bearer"  # noqa: S105
    expires_in: int
    device_id: uuid.UUID


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: EmailStr
    display_name: str
    email_verified_at: datetime | None
    created_at: datetime


class DeviceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    platform: str
    created_at: datetime
    last_seen_at: datetime
    current: bool = False


class PublicUserOut(BaseModel):
    """What other people may see about you: no email, no dates."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    display_name: str
