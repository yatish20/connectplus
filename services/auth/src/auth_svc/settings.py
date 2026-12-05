from functools import lru_cache

from cp_common import BaseServiceSettings


class Settings(BaseServiceSettings):
    service_name: str = "auth-svc"
    database_url: str = "postgresql+asyncpg://connectplus:connectplus@localhost:5432/auth"

    access_token_ttl_s: int = 15 * 60  # 15 minutes
    refresh_token_ttl_s: int = 30 * 24 * 3600  # 30 days

    # Requests per minute per client IP
    register_limit_per_min: int = 5
    login_limit_per_min: int = 10
    refresh_limit_per_min: int = 30


@lru_cache
def get_settings() -> Settings:
    return Settings()
