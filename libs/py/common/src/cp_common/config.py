from pydantic_settings import BaseSettings, SettingsConfigDict


class BaseServiceSettings(BaseSettings):
    """Settings every service shares. Values come from environment variables or .env."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    service_name: str = "service"
    env: str = "dev"  # dev | test | staging | prod
    log_level: str = "INFO"

    redis_url: str = "redis://localhost:6379/0"

    # Phase 0 uses one shared HS256 secret. Phase 6 moves to RS256 + a JWKS endpoint
    # so services verify tokens with a public key and only auth-svc can sign.
    jwt_secret: str = "dev-only-change-me-dev-only-change-me"  # noqa: S105
    jwt_algorithm: str = "HS256"
    jwt_issuer: str = "connectplus-auth"

    @property
    def is_dev(self) -> bool:
        return self.env in {"dev", "test"}
