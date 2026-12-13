"""Shared building blocks for every ConnectPlus Python service."""

from cp_common.auth import (
    AuthUser,
    current_user,
    decode_access_token,
    is_device_revoked,
    mark_devices_revoked,
    revoked_device_key,
)
from cp_common.config import BaseServiceSettings
from cp_common.logging import configure_logging
from cp_common.middleware import RequestIdMiddleware, client_ip

__all__ = [
    "AuthUser",
    "BaseServiceSettings",
    "RequestIdMiddleware",
    "client_ip",
    "configure_logging",
    "current_user",
    "decode_access_token",
    "is_device_revoked",
    "mark_devices_revoked",
    "revoked_device_key",
]
