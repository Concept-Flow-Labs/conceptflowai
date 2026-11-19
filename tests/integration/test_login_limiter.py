from uuid import uuid4

import pytest

from conceptflowai.auth.rate_limit import RedisLoginLimiter
from conceptflowai.auth.store import token_digest
from conceptflowai.config import Settings

pytestmark = pytest.mark.integration


def test_login_limit_is_atomic_bounded_and_expires() -> None:
    settings = Settings()
    limiter = RedisLoginLimiter(settings.redis_url.get_secret_value(), 2)
    origin = "test:" + uuid4().hex
    key = "conceptflowai:login:" + token_digest(origin)
    try:
        assert all(limiter.allow(origin) for _ in range(20))
        assert not limiter.allow(origin)
        ttl = limiter.client.ttl(key)
        assert isinstance(ttl, int) and 0 < ttl <= 60
    finally:
        limiter.client.delete(key)
        limiter.client.close()
