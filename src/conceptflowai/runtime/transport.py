"""Reconstructible identifier-only Redis wakeups; PostgreSQL remains authoritative."""

import json
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry

QUEUE_KEY = "conceptflowai:runtime:wakeups:v1"
MAX_QUEUE_MESSAGES = 10_000
MAX_MESSAGE_BYTES = 512


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


class TransportError(RuntimeError):
    def __init__(self) -> None:
        super().__init__("Runtime wakeup transport is unavailable.")


@dataclass(frozen=True)
class Wakeup:
    workspace_id: UUID
    run_id: UUID
    step_id: UUID | None = None

    def encode(self) -> bytes:
        return json.dumps(
            {
                "workspace_id": str(self.workspace_id),
                "run_id": str(self.run_id),
                "step_id": str(self.step_id) if self.step_id else None,
            },
            separators=(",", ":"),
        ).encode()

    @classmethod
    def decode(cls, value: object) -> "Wakeup | None":
        if not isinstance(value, bytes | str) or len(value) > MAX_MESSAGE_BYTES:
            return None
        try:
            body = json.loads(value, object_pairs_hook=_unique_object)
            if not isinstance(body, dict) or set(body) != {"workspace_id", "run_id", "step_id"}:
                return None
            for key in ("workspace_id", "run_id", "step_id"):
                item = body[key]
                if key == "step_id" and item is None:
                    continue
                if not isinstance(item, str) or str(UUID(item)) != item:
                    return None
            return cls(
                UUID(body["workspace_id"]),
                UUID(body["run_id"]),
                UUID(body["step_id"]) if body["step_id"] else None,
            )
        except (ValueError, TypeError, KeyError, RecursionError):
            return None


class WakeupTransport(Protocol):
    def publish(self, message: Wakeup) -> None: ...

    def poll(self, wait_seconds: float = 0) -> Wakeup | None: ...

    def close(self) -> None: ...


class RedisWakeups:
    def __init__(
        self, redis_url: str, timeout_seconds: float = 2, client: Redis | None = None
    ) -> None:
        if not 0 < timeout_seconds <= 10:
            raise ValueError("Use a bounded runtime transport timeout")
        self.timeout_seconds = timeout_seconds
        try:
            self.client: Redis = (
                client
                if client is not None
                else Redis.from_url(
                    redis_url,
                    socket_timeout=timeout_seconds,
                    socket_connect_timeout=timeout_seconds,
                    retry=Retry(NoBackoff(), 0),
                    decode_responses=False,
                )
            )
        except (RedisError, ValueError):
            raise TransportError() from None

    def publish(self, message: Wakeup) -> None:
        try:
            # The capped list is only a hint: losing or dropping any entry is
            # recoverable by the SQL claim/reconciliation path.
            with self.client.pipeline(transaction=True) as pipeline:
                pipeline.lpush(QUEUE_KEY, message.encode())
                pipeline.ltrim(QUEUE_KEY, 0, MAX_QUEUE_MESSAGES - 1)
                pipeline.execute()
        except (RedisError, OSError):
            raise TransportError() from None

    def poll(self, wait_seconds: float = 0) -> Wakeup | None:
        if not 0 <= wait_seconds <= 10:
            raise ValueError("Use a bounded runtime wakeup wait")
        try:
            if wait_seconds:
                item = self.client.brpop(
                    QUEUE_KEY, timeout=min(wait_seconds, self.timeout_seconds / 2)
                )
                value = item[1] if isinstance(item, tuple | list) and len(item) == 2 else None
            else:
                value = self.client.rpop(QUEUE_KEY)
            return Wakeup.decode(value)
        except (RedisError, OSError):
            raise TransportError() from None

    def close(self) -> None:
        self.client.close()
