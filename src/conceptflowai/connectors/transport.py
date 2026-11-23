"""Bounded HTTPS egress with verified TLS and DNS pinned to the actual peer.

Provider plans contain no credentials or destination origin. Only the trusted
connector broker supplies those. Environment proxies and automatic redirects
are deliberately absent from this transport.
"""

from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol
from urllib.parse import quote, unquote, urlencode, urlsplit

from conceptflowai.connectors.configuration import ConnectorPolicy
from conceptflowai.connectors.contracts import (
    MAX_BINARY_BYTES,
    MAX_JSON_BYTES,
    ConnectorError,
    RequestPlan,
    Response,
)
from conceptflowai.sandbox.contract import decode_json, encode_json
from conceptflowai.sandbox.errors import SandboxError

_FORBIDDEN_HEADERS = {
    "authorization",
    "cookie",
    "host",
    "proxy-authorization",
    "proxy-connection",
    "connection",
    "content-length",
    "transfer-encoding",
    "accept-encoding",
    "x-api-key",
    "api-key",
}


def _text(value: str, maximum: int = 8192) -> bool:
    return (
        isinstance(value, str)
        and len(value) <= maximum
        and all(32 <= ord(character) <= 126 for character in value)
    )


def origin(value: str) -> tuple[str, int]:
    """Parse an exact HTTPS origin; no credentials, paths or ambiguous hosts."""
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        if (
            not _text(value, 2048)
            or parsed.scheme != "https"
            or not host
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or "\\" in value
            or "%" in host
            or host.endswith(".")
            or any(character not in "abcdefghijklmnopqrstuvwxyz0123456789.-:" for character in host)
        ):
            raise ValueError
        port = parsed.port or 443
        if not 1 <= port <= 65535:
            raise ValueError
        return host, port
    except (ValueError, TypeError, AttributeError):
        raise ConnectorError("CONNECTOR_ORIGIN_INVALID") from None


def request_target(plan: RequestPlan) -> str:
    path = plan.path
    if (
        not _text(path, 8192)
        or not path.startswith("/")
        or path.startswith("//")
        or "?" in path
        or "#" in path
        or "\\" in path
    ):
        raise ConnectorError("CONNECTOR_REQUEST_INVALID")
    # Percent-encoded traversal must not escape an operation's fixed namespace.
    decoded = path
    for _ in range(3):
        decoded = unquote(decoded)
        if (
            "\\" in decoded
            or any(ord(char) < 32 or ord(char) == 127 for char in decoded)
            or any(part in {".", ".."} for part in decoded.split("/"))
        ):
            raise ConnectorError("CONNECTOR_REQUEST_INVALID")
    if len(plan.query) > 100 or any(
        not _text(key, 200)
        or not isinstance(value, str)
        or len(value) > 8192
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
        for key, value in plan.query
    ):
        raise ConnectorError("CONNECTOR_REQUEST_INVALID")
    query = urlencode(plan.query, doseq=False, quote_via=quote)
    return path + ("?" + query if query else "")


def resolve_destination(
    host: str,
    port: int,
    private_networks: Sequence[str] = (),
    resolver: Callable[..., Any] = socket.getaddrinfo,
) -> tuple[str, ...]:
    """Validate every DNS answer, then connect to one validated numeric address."""
    try:
        networks = tuple(ipaddress.ip_network(value, strict=True) for value in private_networks)
        resolved = resolver(host, port, type=socket.SOCK_STREAM)
        addresses = tuple(dict.fromkeys(str(ipaddress.ip_address(item[4][0])) for item in resolved))
        if not addresses or len(addresses) > 32:
            raise ValueError
        for value in addresses:
            address = ipaddress.ip_address(value)
            if address.version == 6 and address.ipv4_mapped is not None:
                address = address.ipv4_mapped
            if (
                address.is_unspecified
                or address.is_multicast
                or address.is_link_local
                or address.is_reserved
            ):
                raise ValueError
            if not address.is_global and not any(address in network for network in networks):
                raise ValueError
        return addresses
    except (OSError, ValueError, TypeError, IndexError):
        raise ConnectorError("CONNECTOR_DESTINATION_FORBIDDEN") from None


class _PinnedConnection(http.client.HTTPSConnection):
    def __init__(
        self, host: str, port: int, address: str, timeout: float, context: ssl.SSLContext
    ) -> None:
        super().__init__(host, port, timeout=timeout, context=context)
        self.address = address
        self.tls_context = context

    def connect(self) -> None:
        peer = socket.create_connection((self.address, self.port), self.timeout)
        try:
            if ipaddress.ip_address(peer.getpeername()[0]) != ipaddress.ip_address(self.address):
                raise ConnectorError("CONNECTOR_DESTINATION_FORBIDDEN")
            self.sock = self.tls_context.wrap_socket(peer, server_hostname=self.host)
        except BaseException:
            peer.close()
            raise


class HttpResponse(Protocol):
    status: int

    def getheaders(self) -> list[tuple[str, str]]: ...
    def read(self, size: int) -> bytes: ...


class HttpConnection(Protocol):
    def connect(self) -> None: ...
    def request(
        self, method: str, url: str, body: bytes | None, headers: Mapping[str, str]
    ) -> None: ...
    def getresponse(self) -> HttpResponse: ...
    def close(self) -> None: ...


ConnectionFactory = Callable[[str, int, str, float, ssl.SSLContext], HttpConnection]


class ConnectorHttpTransport:
    def __init__(
        self,
        *,
        resolver: Callable[..., Any] = socket.getaddrinfo,
        connection_factory: ConnectionFactory = _PinnedConnection,
        tls_context: ssl.SSLContext | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.resolver, self.connection_factory, self.clock = resolver, connection_factory, clock
        self.context = tls_context or ssl.create_default_context()
        if self.context.verify_mode != ssl.CERT_REQUIRED or not self.context.check_hostname:
            raise ConnectorError("CONNECTOR_TLS_INVALID")
        self.context.minimum_version = max(self.context.minimum_version, ssl.TLSVersion.TLSv1_2)
        self.context.set_alpn_protocols(["http/1.1"])

    @staticmethod
    def _stopped(cancelled: Callable[[], bool] | None) -> bool:
        try:
            return bool(cancelled and cancelled())
        except Exception:
            return True

    def execute(
        self,
        plan: RequestPlan,
        policy: ConnectorPolicy,
        *,
        auth_headers: Mapping[str, str] | None = None,
        write: bool = False,
        cancelled: Callable[[], bool] | None = None,
    ) -> Response:
        if plan.method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
            raise ConnectorError("CONNECTOR_REQUEST_INVALID")
        host, port = origin(policy.base_url)
        if policy.allowed_origins and (host, port) not in {
            origin(item) for item in policy.allowed_origins
        }:
            raise ConnectorError("CONNECTOR_ORIGIN_FORBIDDEN")
        target = request_target(plan)
        headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
        for key, value in plan.headers:
            if (
                not _text(key, 100)
                or not key
                or not _text(value)
                or key.lower() in _FORBIDDEN_HEADERS
            ):
                raise ConnectorError("CONNECTOR_HEADER_FORBIDDEN")
            headers[key] = value
        for key, value in (auth_headers or {}).items():
            if (
                not _text(key, 100)
                or not key
                or not _text(value, 16384)
                or key.lower()
                in {
                    "host",
                    "cookie",
                    "proxy-authorization",
                    "connection",
                    "content-length",
                    "transfer-encoding",
                }
            ):
                raise ConnectorError("CONNECTOR_CREDENTIAL_INVALID")
            headers[key] = value
        payload = plan.body_bytes
        if payload is not None and plan.json_body is not None:
            raise ConnectorError("CONNECTOR_REQUEST_INVALID")
        if payload is None and plan.json_body is not None:
            try:
                payload = encode_json(plan.json_body, MAX_JSON_BYTES, "SANDBOX_INPUT_INVALID")
            except SandboxError:
                raise ConnectorError("CONNECTOR_REQUEST_LIMIT") from None
            headers.setdefault("Content-Type", "application/json")
        if payload is not None and len(payload) > MAX_JSON_BYTES:
            raise ConnectorError("CONNECTOR_REQUEST_LIMIT")
        deadline = self.clock() + policy.timeout_seconds
        dispatched = False
        requests = 0
        while True:
            connection: HttpConnection | None = None
            try:
                if self._stopped(cancelled):
                    raise ConnectorError(
                        "CONNECTOR_CANCELLED", outcome_unknown=write and dispatched
                    )
                remaining = deadline - self.clock()
                if remaining <= 0:
                    raise ConnectorError("CONNECTOR_TIMEOUT", outcome_unknown=write and dispatched)
                addresses = resolve_destination(host, port, policy.private_networks, self.resolver)
                connection = self.connection_factory(
                    host, port, addresses[0], min(5, remaining), self.context
                )
                connection.connect()
                if self._stopped(cancelled):
                    raise ConnectorError(
                        "CONNECTOR_CANCELLED", outcome_unknown=write and dispatched
                    )
                # Once request() begins, a failed write response is uncertain.
                dispatched = True
                requests += 1
                connection.request(plan.method, target, payload, headers)
                reply = connection.getresponse()
                pairs = reply.getheaders()
                if len(pairs) > 100 or sum(len(key) + len(value) for key, value in pairs) > 32768:
                    raise ConnectorError("CONNECTOR_RESPONSE_LIMIT", outcome_unknown=write)
                response_headers: dict[str, str] = {}
                for key, value in pairs:
                    lowered = key.lower()
                    if lowered in response_headers and lowered in {
                        "content-length",
                        "content-type",
                        "location",
                        "content-encoding",
                    }:
                        raise ConnectorError("CONNECTOR_RESPONSE_INVALID", outcome_unknown=write)
                    response_headers[lowered] = value
                if reply.status in {301, 302, 303, 307, 308}:
                    if not (
                        plan.allow_download_redirect
                        and plan.method == "GET"
                        and plan.response_kind == "binary"
                    ):
                        raise ConnectorError("CONNECTOR_REDIRECT_FORBIDDEN", outcome_unknown=write)
                    location = response_headers.get("location", "")
                    parsed = urlsplit(location)
                    redirected_origin = f"{parsed.scheme}://{parsed.netloc}"
                    if not _text(location, 8192) or origin(redirected_origin) not in {
                        origin(item) for item in policy.download_origins
                    }:
                        raise ConnectorError("CONNECTOR_REDIRECT_FORBIDDEN")
                    if (
                        parsed.username is not None
                        or parsed.password is not None
                        or parsed.fragment
                        or requests >= policy.max_requests
                    ):
                        raise ConnectorError("CONNECTOR_REDIRECT_FORBIDDEN")
                    host, port = origin(redirected_origin)
                    target = parsed.path + ("?" + parsed.query if parsed.query else "")
                    # Signed URLs are short-lived transport-only capabilities.
                    # No bearer/custom credential or cookies cross that redirect.
                    headers = {"Accept-Encoding": "identity"}
                    continue
                retry = response_headers.get("retry-after", "")
                retry_after = (
                    min(86400, int(retry))
                    if retry.isascii() and retry.isdecimal() and len(retry) <= 8
                    else None
                )
                if not 200 <= reply.status < 300:
                    code = {
                        401: "CONNECTOR_RECONNECT_REQUIRED",
                        403: "CONNECTOR_PERMISSION_DENIED",
                        404: "CONNECTOR_NOT_FOUND",
                        409: "CONNECTOR_CONFLICT",
                        412: "CONNECTOR_CONFLICT",
                        429: "CONNECTOR_RATE_LIMITED",
                        529: "CONNECTOR_RATE_LIMITED",
                    }.get(reply.status, "CONNECTOR_PROVIDER_FAILED")
                    raise ConnectorError(
                        code,
                        outcome_unknown=write and reply.status >= 500,
                        retry_after_seconds=retry_after,
                    )
                if plan.response_kind == "status":
                    # A webhook acknowledges delivery through its HTTP status. Close without
                    # reading or retaining the service's response body.
                    return Response(None, status_code=reply.status, request_count=requests)
                if response_headers.get("content-encoding", "identity").lower() not in {
                    "",
                    "identity",
                }:
                    raise ConnectorError("CONNECTOR_RESPONSE_ENCODING", outcome_unknown=write)
                maximum = min(
                    policy.max_response_bytes,
                    MAX_BINARY_BYTES if plan.response_kind == "binary" else MAX_JSON_BYTES,
                )
                declared = response_headers.get("content-length")
                if declared is not None and (
                    not declared.isascii()
                    or not declared.isdecimal()
                    or len(declared) > 10
                    or int(declared) > maximum
                ):
                    raise ConnectorError("CONNECTOR_RESPONSE_LIMIT", outcome_unknown=write)
                body = bytearray()
                while True:
                    if self._stopped(cancelled) or self.clock() >= deadline:
                        raise ConnectorError(
                            "CONNECTOR_CANCELLED"
                            if self._stopped(cancelled)
                            else "CONNECTOR_TIMEOUT",
                            outcome_unknown=write,
                        )
                    chunk = reply.read(min(8192, maximum + 1 - len(body)))
                    if not chunk:
                        break
                    body.extend(chunk)
                    if len(body) > maximum:
                        raise ConnectorError("CONNECTOR_RESPONSE_LIMIT", outcome_unknown=write)
                result_value: Any = bytes(body)
                if plan.response_kind == "json":
                    if not body and reply.status in {201, 202, 204}:
                        result_value = {}
                    else:
                        media = response_headers.get("content-type", "").split(";", 1)[0].lower()
                        if media != "application/json" and not media.endswith("+json"):
                            raise ConnectorError(
                                "CONNECTOR_RESPONSE_INVALID", outcome_unknown=write
                            )
                        try:
                            result_value = decode_json(
                                bytes(body), maximum, "SANDBOX_OUTPUT_INVALID"
                            )
                        except SandboxError:
                            raise ConnectorError(
                                "CONNECTOR_RESPONSE_INVALID", outcome_unknown=write
                            ) from None
                # Do not retain cookies, locations or signed capabilities as output.
                safe_headers = {
                    key: value
                    for key, value in response_headers.items()
                    if key
                    in {
                        "content-type",
                        "etag",
                        "last-modified",
                        "request-id",
                        "x-request-id",
                        "retry-after",
                    }
                }
                return Response(
                    value=result_value,
                    headers=safe_headers,
                    status_code=reply.status,
                    request_count=requests,
                )
            except ConnectorError:
                raise
            except (OSError, ValueError, http.client.HTTPException, ssl.SSLError):
                raise ConnectorError(
                    "CONNECTOR_TRANSPORT_FAILED", outcome_unknown=write and dispatched
                ) from None
            finally:
                if connection is not None:
                    connection.close()
