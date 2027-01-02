"""Per-user rate limits on the API's write routes, counted in Redis.

A fixed window per user and bucket: the first request sets a counter with the window as
its TTL (one SET NX EX, so a key can never be left without one), later ones INCR it.
Past the limit: 429 with Retry-After. The owner has none. If Redis can't be reached the
request goes through: free runs and the budgets still cap the cost, and a Redis blip
shouldn't lock every visitor out.
"""

import logging
from functools import lru_cache
from typing import Any, Protocol

import redis
from fastapi import Depends, HTTPException, status

from api.auth import CurrentUser, is_owner
from api.config import get_settings

logger = logging.getLogger(__name__)


class Counter(Protocol):
    def pipeline(self) -> Any: ...


@lru_cache(maxsize=1)
def counter() -> Counter:
    """One Redis client per process (it pools its connections); tests swap in a fake."""
    return redis.Redis.from_url(
        get_settings().redis_url, socket_connect_timeout=1, socket_timeout=1
    )


def hits(store: Counter, key: str, window_seconds: int) -> int:
    """Count one request in key's window; return the count so far."""
    pipe = store.pipeline()
    pipe.set(key, 0, ex=window_seconds, nx=True)
    pipe.incr(key)
    return int(pipe.execute()[1])


def rate_limit(bucket: str, limit: int, window_seconds: int) -> Any:
    """A route dependency: at most `limit` requests per user per window in this bucket."""

    def check(user: CurrentUser) -> None:
        if is_owner(user):
            return
        try:
            count = hits(counter(), f"ratelimit:{bucket}:{user.id}", window_seconds)
        except redis.RedisError as exc:
            logger.warning("rate limit not checked, Redis unavailable: %s", exc)
            return
        if count > limit:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "Too many requests: try again in a little while",
                headers={"Retry-After": str(window_seconds)},
            )

    return Depends(check)
