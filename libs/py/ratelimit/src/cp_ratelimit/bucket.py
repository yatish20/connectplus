"""Token bucket rate limiter shared by every service instance through Redis.

How it works
------------
Each key (say "login:ip:1.2.3.4") owns a bucket that holds up to `capacity` tokens
and refills continuously at `refill_per_sec`. A request spends `cost` tokens; if the
bucket has too few, the request is rejected and told how long to wait.

Why a Lua script
----------------
Read-refill-spend-write must happen as one step. Done as separate Redis commands, two
API pods could both read "1 token left" and both let a request through. Redis runs a
Lua script atomically, so the whole decision is race-free across any number of pods.

The script reads the clock from Redis (TIME) rather than from the caller, so pods
with skewed clocks still agree.
"""

from dataclasses import dataclass

from redis.asyncio import Redis

_LUA = """
local key      = KEYS[1]
local capacity = tonumber(ARGV[1])
local rate     = tonumber(ARGV[2])
local cost     = tonumber(ARGV[3])

local t   = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)

local state  = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(state[1])
local ts     = tonumber(state[2])
if tokens == nil then
  tokens = capacity
  ts = now
end

local elapsed = math.max(0, now - ts) / 1000.0
tokens = math.min(capacity, tokens + elapsed * rate)

local allowed = 0
local retry_after = 0
if tokens >= cost then
  tokens = tokens - cost
  allowed = 1
else
  retry_after = (cost - tokens) / rate
end

redis.call('HSET', key, 'tokens', tokens, 'ts', now)
-- An idle bucket is full again after capacity/rate seconds; drop it then.
redis.call('PEXPIRE', key, math.ceil(capacity / rate * 1000) + 1000)

-- Redis truncates Lua numbers to integers in replies, so send floats as strings.
return {allowed, tostring(tokens), tostring(retry_after)}
"""


@dataclass(frozen=True)
class Decision:
    allowed: bool
    remaining: float
    retry_after: float  # seconds until `cost` tokens are available; 0 when allowed


class TokenBucket:
    def __init__(
        self,
        redis: Redis,
        *,
        capacity: int,
        refill_per_sec: float,
        prefix: str = "rl",
    ) -> None:
        if capacity <= 0 or refill_per_sec <= 0:
            raise ValueError("capacity and refill_per_sec must be positive")
        self.redis = redis
        self.capacity = capacity
        self.refill_per_sec = refill_per_sec
        self.prefix = prefix
        self._script = redis.register_script(_LUA)

    @classmethod
    def per_minute(cls, redis: Redis, limit: int, prefix: str = "rl") -> "TokenBucket":
        """`limit` requests per minute, allowing a burst of up to `limit`."""
        return cls(redis, capacity=limit, refill_per_sec=limit / 60.0, prefix=prefix)

    async def hit(self, key: str, cost: int = 1) -> Decision:
        allowed, remaining, retry_after = await self._script(
            keys=[f"{self.prefix}:{key}"],
            args=[self.capacity, self.refill_per_sec, cost],
        )
        return Decision(
            allowed=bool(int(allowed)),
            remaining=float(remaining),
            retry_after=float(retry_after),
        )
