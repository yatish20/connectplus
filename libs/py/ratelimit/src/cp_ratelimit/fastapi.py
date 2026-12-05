"""FastAPI dependency wrapping TokenBucket.

    login_limit = RateLimit("login", per_minute=10, key=lambda r: client_ip(r))

    @router.post("/login", dependencies=[Depends(login_limit)])
    async def login(...): ...

The Redis client is read from `request.app.state.redis`, set in the app's lifespan.
"""

import math
from collections.abc import Callable

from fastapi import HTTPException, Request, Response, status

from cp_ratelimit.bucket import TokenBucket


class RateLimit:
    def __init__(
        self,
        name: str,
        *,
        per_minute: int,
        key: Callable[[Request], str],
        fail_open: bool = True,
    ) -> None:
        self.name = name
        self.per_minute = per_minute
        self.key = key
        # If Redis is down, letting traffic through (fail open) keeps the app usable;
        # flip to fail closed for endpoints where abuse is worse than an outage.
        self.fail_open = fail_open
        self._bucket: TokenBucket | None = None

    def _get_bucket(self, request: Request) -> TokenBucket:
        if self._bucket is None or self._bucket.redis is not request.app.state.redis:
            self._bucket = TokenBucket.per_minute(
                request.app.state.redis, self.per_minute, prefix=f"rl:{self.name}"
            )
        return self._bucket

    async def __call__(self, request: Request, response: Response) -> None:
        try:
            decision = await self._get_bucket(request).hit(self.key(request))
        except Exception:
            if self.fail_open:
                return
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "rate_limiter_down") from None

        response.headers["RateLimit-Limit"] = str(self.per_minute)
        response.headers["RateLimit-Remaining"] = str(math.floor(decision.remaining))
        if not decision.allowed:
            retry = max(1, math.ceil(decision.retry_after))
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "rate_limited",
                headers={
                    "Retry-After": str(retry),
                    "RateLimit-Limit": str(self.per_minute),
                    "RateLimit-Remaining": "0",
                },
            )
