from functools import lru_cache

from cp_common import BaseServiceSettings


class Settings(BaseServiceSettings):
    service_name: str = "auth-svc"
    database_url: str = "postgresql+asyncpg://connectplus:connectplus@localhost:5432/auth"

    access_token_ttl_s: int = 15 * 60  # 15 minutes
    refresh_token_ttl_s: int = 30 * 24 * 3600  # 30 days
    verify_email_ttl_s: int = 24 * 3600  # email verification link
    reset_password_ttl_s: int = 30 * 60  # password reset link

    # The web app keeps its refresh token in this httpOnly cookie, scoped to /auth.
    refresh_cookie_name: str = "cp_refresh"

    # Links in emails point here.
    web_url: str = "http://localhost:3000"

    # Outgoing mail. Empty host = print emails to the log instead of sending them.
    smtp_host: str = ""
    smtp_port: int = 1025
    mail_from: str = "ConnectPlus <no-reply@connectplus.local>"

    # Delete expired refresh tokens this often (seconds). 0 turns the job off.
    token_purge_interval_s: int = 3600

    # Requests per minute per client IP
    register_limit_per_min: int = 5
    login_limit_per_min: int = 10
    refresh_limit_per_min: int = 30
    email_limit_per_min: int = 5  # forgot-password and resend-verification
    lookup_limit_per_min: int = 30  # find-a-person-by-email

    @property
    def cookie_secure(self) -> bool:
        # Browsers only send Secure cookies over https. Local dev is plain http.
        return not self.is_dev


@lru_cache
def get_settings() -> Settings:
    return Settings()
