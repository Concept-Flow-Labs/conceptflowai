"""Atomic, bounded login throttling with no raw client addresses in Redis keys."""

import hashlib
from typing import Protocol

from redis import Redis
from redis.exceptions import RedisError


class LoginLimiter(Protocol):
    def allow(self, origin: str) -> bool: ...


class RedisLoginLimiter:
    def __init__(self, redis_url: str, timeout_seconds: float) -> None:
        self.client: Redis = Redis.from_url(
            redis_url,
            socket_timeout=timeout_seconds,
            socket_connect_timeout=timeout_seconds,
        )

    def allow(self, origin: str) -> bool:
        key = "conceptflowai:login:" + hashlib.sha256(origin.encode()).hexdigest()
        count = self.client.eval(
            "local n=redis.call('INCR',KEYS[1]); "
            "if n==1 then redis.call('EXPIRE',KEYS[1],60) end; return n",
            1,
            key,
        )
        if not isinstance(count, int):
            raise RedisError("Unexpected login limiter response")
        return count <= 20
