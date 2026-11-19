import json
from typing import cast
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from redis import Redis
from redis.exceptions import ConnectionError

from conceptflowai.runtime.transport import MAX_MESSAGE_BYTES, RedisWakeups, TransportError, Wakeup


def test_identifier_wakeup_roundtrip_with_and_without_step() -> None:
    for step in (None, uuid4()):
        message = Wakeup(uuid4(), uuid4(), step)
        assert Wakeup.decode(message.encode()) == message
        assert len(message.encode()) <= MAX_MESSAGE_BYTES
        assert set(json.loads(message.encode())) == {"workspace_id", "run_id", "step_id"}


@pytest.mark.parametrize(
    "payload",
    [
        None,
        4,
        b"not-json",
        b'{"workspace_id":"first","workspace_id":"second","run_id":"x","step_id":null}',
        b"[]",
        b'{"run_id":"private"}',
        b"[" * 200,
        b"x" * (MAX_MESSAGE_BYTES + 1),
        json.dumps(
            {
                "workspace_id": str(uuid4()),
                "run_id": str(uuid4()),
                "step_id": None,
                "input": "private",
            }
        ),
        json.dumps({"workspace_id": "invalid", "run_id": str(uuid4()), "step_id": None}),
        json.dumps({"workspace_id": str(uuid4()), "run_id": str(uuid4()), "step_id": []}),
    ],
)
def test_malformed_or_payload_bearing_wakeups_are_discarded(payload: object) -> None:
    assert Wakeup.decode(payload) is None


def test_transport_delivers_only_identifiers_and_discards_bad_hints() -> None:
    client = MagicMock(spec=Redis)
    message = Wakeup(uuid4(), uuid4(), uuid4())
    client.rpop.side_effect = [message.encode(), b"malformed", None]
    transport = RedisWakeups("redis://localhost/0", client=cast(Redis, client))
    assert transport.poll() == message
    assert transport.poll() is None
    assert transport.poll() is None
    transport.publish(message)
    pipeline = client.pipeline.return_value.__enter__.return_value
    assert pipeline.lpush.call_args.args[1] == message.encode()
    pipeline.execute.assert_called_once()
    transport.close()
    client.close.assert_called_once()


@pytest.mark.parametrize("operation", ["poll", "publish"])
def test_transport_failure_never_exposes_dependency_credentials(operation: str) -> None:
    client = MagicMock(spec=Redis)
    failure = ConnectionError("private password and host")
    client.rpop.side_effect = failure
    client.pipeline.side_effect = failure
    transport = RedisWakeups("redis://localhost/0", client=cast(Redis, client))
    with pytest.raises(TransportError) as caught:
        if operation == "publish":
            transport.publish(Wakeup(uuid4(), uuid4()))
        else:
            transport.poll()
    assert "private" not in str(caught.value)
    assert "password" not in str(caught.value)


@pytest.mark.parametrize("timeout", [0, -1, 11])
def test_transport_requires_bounded_timeouts(timeout: float) -> None:
    with pytest.raises(ValueError):
        RedisWakeups("redis://localhost/0", timeout_seconds=timeout)


def test_blocking_hint_wait_is_bounded_by_socket_timeout() -> None:
    client = MagicMock(spec=Redis)
    message = Wakeup(uuid4(), uuid4())
    client.brpop.return_value = (b"queue", message.encode())
    transport = RedisWakeups("redis://localhost/0", timeout_seconds=2, client=cast(Redis, client))
    assert transport.poll(wait_seconds=10) == message
    assert client.brpop.call_args.kwargs["timeout"] == 1


@pytest.mark.parametrize("wait", [-1, 11])
def test_wakeup_wait_requires_bounded_duration(wait: float) -> None:
    client = MagicMock(spec=Redis)
    transport = RedisWakeups("redis://localhost/0", client=cast(Redis, client))
    with pytest.raises(ValueError):
        transport.poll(wait_seconds=wait)
