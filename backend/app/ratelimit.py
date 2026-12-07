"""Per-agent rate limit in Redis: a fixed window counter.

Key `rl:agent:<id>:<window number>`, INCR on every request, expires after the window.
If the count goes over the limit the request is refused (HTTP 429).

Fails CLOSED: if Redis can't be reached, the request is refused (HTTP 503), not allowed.
For a payments system "temporarily unavailable" is far safer than "unlimited".

Fixed window vs sliding window: a fixed window can let up to 2× the limit through across a
window boundary (end of one minute + start of the next). That's acceptable here because the
budget rules, not the rate limit, are what protect the money. The rate limit only slows
an agent that's hammering the API, e.g. retrying with small amounts to probe the limits.
"""

from dataclasses import dataclass

from redis.asyncio import Redis
from redis.exceptions import RedisError


class RateLimiterUnavailable(Exception):
    """Redis is down: refuse the request (fail closed)."""


@dataclass(frozen=True)
class RateResult:
    allowed: bool
    count: int
    limit: int
    retry_after_s: int


class RateLimiter:
    def __init__(self, redis: Redis, limit: int, window_s: int = 60):
        self.redis = redis
        self.limit = limit
        self.window_s = window_s

    async def hit(self, agent_id: int, now_ts: float) -> RateResult:
        window = int(now_ts // self.window_s)
        key = f"rl:agent:{agent_id}:{window}"
        try:
            async with self.redis.pipeline(transaction=True) as pipe:
                pipe.incr(key)
                pipe.expire(key, self.window_s * 2)
                count, _ = await pipe.execute()
        except (RedisError, OSError) as exc:
            raise RateLimiterUnavailable(str(exc)) from exc
        retry_after = self.window_s - int(now_ts % self.window_s)
        return RateResult(count <= self.limit, count, self.limit, retry_after)
