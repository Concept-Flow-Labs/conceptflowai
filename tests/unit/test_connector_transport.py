"""Real policy checks with deterministic IO; no provider keys or network calls."""

from collections.abc import Callable
from time import monotonic
from typing import Any
from uuid import uuid4

import pytest

from conceptflowai.connectors.configuration import ConnectorPolicy
from conceptflowai.connectors.contracts import ConnectorError, RequestPlan
from conceptflowai.connectors.transport import (
    ConnectorHttpTransport,
    origin,
    request_target,
    resolve_destination,
)


def policy(**changes: Any) -> ConnectorPolicy:
    return ConnectorPolicy(
        id="fixture",
        label="Fixture",
        provider="http",
        workspace_id=uuid4(),
        owner_user_id=uuid4(),
        base_url="https://api.example.com",
        allowed_operations=("http.get_json",),
        **changes,
    )


class Reply:
    def __init__(
        self, body: bytes = b'{"ok":true}', status: int = 200, headers: dict[str, str] | None = None
    ) -> None:
        self.body, self.status = body, status
        self.headers = {"content-type": "application/json", **(headers or {})}
        self.offset = 0

    def getheaders(self) -> list[tuple[str, str]]:
        return list(self.headers.items())

    def read(self, size: int) -> bytes:
        result = self.body[self.offset : self.offset + size]
        self.offset += len(result)
        return result


class Connection:
    def __init__(self, reply: Reply, failure: str | None = None) -> None:
        self.reply, self.failure = reply, failure
        self.calls: list[Any] = []
        self.closed = False

    def connect(self) -> None:
        if self.failure == "connect":
            raise OSError("private-marker")

    def request(self, method: str, url: str, body: bytes | None, headers: Any) -> None:
        self.calls.append((method, url, body, dict(headers)))
        if self.failure == "request":
            raise OSError("private-marker")

    def getresponse(self) -> Reply:
        return self.reply

    def close(self) -> None:
        self.closed = True


def resolver(host: str, port: int, **options: Any) -> list[Any]:
    return [(None, None, None, None, ("1.1.1.1", port))]


def transport(
    *connections: Connection, clock: Callable[[], float] | None = None
) -> ConnectorHttpTransport:
    pending = list(connections)

    def factory(*args: Any) -> Connection:
        assert args[2] == "1.1.1.1"
        assert args[4].check_hostname
        return pending.pop(0)

    return ConnectorHttpTransport(
        resolver=resolver, connection_factory=factory, clock=clock or monotonic
    )


@pytest.mark.parametrize("status", [200, 201, 202, 204])
def test_webhook_status_does_not_consume_the_response_body(status: int) -> None:
    reply = Reply(b"accepted", status, {"content-type": "text/plain", "content-length": "8"})
    connection = Connection(reply)
    result = transport(connection).execute(
        RequestPlan("POST", "/approved", json_body={"event": "ready"}, response_kind="status"),
        policy(max_response_bytes=1),
        write=True,
    )
    assert result.status_code == status and result.value is None and result.request_count == 1
    assert reply.offset == 0 and connection.closed


@pytest.mark.parametrize(
    "url",
    [
        "http://api.example.com",
        "https://user:secret@api.example.com",
        "https://api.example.com/path",
        "https://api.example.com?x=1",
        "https://api.example.com#private",
        "https://api.example.com.",
        "https://%31%32%37.0.0.1",
        "https://api.example.com\\@localhost",
        "https://api.example.com\n",
    ],
)
def test_origins_reject_ambiguous_and_non_tls_destinations(url: str) -> None:
    with pytest.raises(ConnectorError):
        origin(url)


@pytest.mark.parametrize(
    "path",
    [
        "//evil.invalid",
        "https://evil.invalid",
        "/a/../secret",
        "/a/%2e%2e/secret",
        "/a/%252e%252e/secret",
        "/a\\secret",
        "/a?token=secret",
        "/a#fragment",
        "/a\r\nx:test",
    ],
)
def test_request_paths_do_not_escape_fixed_operation_namespace(path: str) -> None:
    with pytest.raises(ConnectorError):
        request_target(RequestPlan("GET", path))


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.1",
        "169.254.169.254",
        "0.0.0.0",
        "::1",
        "::ffff:127.0.0.1",
        "fc00::1",
        "fe80::1",
        "224.0.0.1",
    ],
)
def test_dns_answers_deny_local_private_metadata_mapped_and_multicast(address: str) -> None:
    with pytest.raises(ConnectorError):
        resolve_destination(
            "api.example.com",
            443,
            resolver=lambda *a, **k: [(None, None, None, None, (address, 443))],
        )


def test_all_dns_answers_must_be_approved_and_private_exception_is_exact() -> None:
    def mixed(*args: Any, **kwargs: Any) -> list[Any]:
        return resolver("fixture", 443) + [(None, None, None, None, ("10.0.0.1", 443))]

    with pytest.raises(ConnectorError):
        resolve_destination("api.example.com", 443, resolver=mixed)
    assert resolve_destination("approved.internal", 443, ("10.0.0.1/32",), mixed) == (
        "1.1.1.1",
        "10.0.0.1",
    )


def test_exact_wire_request_has_broker_credentials_bounded_json_and_no_proxy() -> None:
    connection = Connection(Reply())
    result = transport(connection).execute(
        RequestPlan("POST", "/records/a%20b", query=(("q", "x/y & z"),), json_body={"value": 0}),
        policy(),
        auth_headers={"Authorization": "Bearer synthetic"},
    )
    assert result.value == {"ok": True}
    method, path, body, headers = connection.calls[0]
    assert (method, path, body) == ("POST", "/records/a%20b?q=x%2Fy%20%26%20z", b'{"value":0}')
    assert headers["Authorization"] == "Bearer synthetic"
    assert headers["Accept-Encoding"] == "identity"
    assert connection.closed


@pytest.mark.parametrize(
    "header",
    [
        "Authorization",
        "Cookie",
        "Host",
        "Content-Length",
        "Transfer-Encoding",
        "Proxy-Authorization",
        "X-API-Key",
    ],
)
def test_user_plans_cannot_supply_credentials_or_framing_headers(header: str) -> None:
    with pytest.raises(ConnectorError) as error:
        transport().execute(RequestPlan("GET", "/", headers=((header, "secret"),)), policy())
    assert error.value.code == "CONNECTOR_HEADER_FORBIDDEN"


@pytest.mark.parametrize("failure,unknown", [("connect", False), ("request", True)])
def test_writes_never_auto_retry_and_distinguish_possible_acceptance(
    failure: str, unknown: bool
) -> None:
    connection = Connection(Reply(), failure)
    with pytest.raises(ConnectorError) as error:
        transport(connection).execute(
            RequestPlan("POST", "/records", json_body={}), policy(), write=True
        )
    assert error.value.outcome_unknown is unknown
    assert "private-marker" not in str(error.value)
    assert len(connection.calls) <= 1 and connection.closed


@pytest.mark.parametrize(
    "status,code,unknown",
    [
        (401, "CONNECTOR_RECONNECT_REQUIRED", False),
        (403, "CONNECTOR_PERMISSION_DENIED", False),
        (404, "CONNECTOR_NOT_FOUND", False),
        (409, "CONNECTOR_CONFLICT", False),
        (412, "CONNECTOR_CONFLICT", False),
        (429, "CONNECTOR_RATE_LIMITED", False),
        (500, "CONNECTOR_PROVIDER_FAILED", True),
    ],
)
def test_http_failures_are_safe_and_preserve_retry_after_without_resending(
    status: int, code: str, unknown: bool
) -> None:
    connection = Connection(Reply(b"private-marker", status, {"retry-after": "7"}))
    with pytest.raises(ConnectorError) as error:
        transport(connection).execute(
            RequestPlan("POST", "/records", json_body={}), policy(), write=True
        )
    assert error.value.code == code and error.value.outcome_unknown is unknown
    assert error.value.retry_after_seconds == 7
    assert "private-marker" not in str(error.value) and len(connection.calls) == 1


def test_signed_download_redirect_strips_all_credentials_and_does_not_return_url() -> None:
    first = Connection(
        Reply(b"", 302, {"location": "https://files.example.com/content?secret=private-marker"})
    )
    second = Connection(
        Reply(b"data", 200, {"content-type": "text/csv", "set-cookie": "private-cookie"})
    )
    result = transport(first, second).execute(
        RequestPlan(
            "GET", "/items/approved/content", response_kind="binary", allow_download_redirect=True
        ),
        policy(download_origins=("https://files.example.com",)),
        auth_headers={"Authorization": "Bearer synthetic", "X-Custom-Key": "synthetic"},
    )
    assert result.value == b"data" and result.request_count == 2
    assert second.calls[0][3] == {"Accept-Encoding": "identity"}
    assert "location" not in result.headers and "set-cookie" not in result.headers
    assert first.closed and second.closed


def test_other_redirects_fail_closed_without_second_request() -> None:
    connection = Connection(Reply(b"", 302, {"location": "https://evil.invalid/private-marker"}))
    with pytest.raises(ConnectorError) as error:
        transport(connection).execute(
            RequestPlan(
                "GET", "/items/id/content", response_kind="binary", allow_download_redirect=True
            ),
            policy(download_origins=("https://files.example.com",)),
        )
    assert error.value.code == "CONNECTOR_REDIRECT_FORBIDDEN" and connection.closed


@pytest.mark.parametrize(
    "reply",
    [
        Reply(b"x" * 262145),
        Reply(b'{"x":1,"x":2}'),
        Reply(b'{"n":NaN}'),
        Reply(b"{}", headers={"content-encoding": "gzip"}),
        Reply(b"{}", headers={"content-length": "99999999999"}),
    ],
)
def test_bounded_strict_response_validation(reply: Reply) -> None:
    connection = Connection(reply)
    with pytest.raises(ConnectorError):
        transport(connection).execute(RequestPlan("GET", "/records"), policy())
    assert connection.closed


def test_cancellation_prevents_dispatch() -> None:
    with pytest.raises(ConnectorError) as error:
        transport().execute(
            RequestPlan("POST", "/records"), policy(), write=True, cancelled=lambda: True
        )
    assert error.value.code == "CONNECTOR_CANCELLED" and not error.value.outcome_unknown
