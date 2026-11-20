"""Actual verified TLS to an owned loopback endpoint, without external accounts."""

import ipaddress
import socket
import ssl
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from conceptflowai.connectors.configuration import ConnectorPolicy
from conceptflowai.connectors.contracts import ConnectorError, RequestPlan
from conceptflowai.connectors.transport import ConnectorHttpTransport


@pytest.fixture
def tls_service(tmp_path: Path) -> Iterator[Any]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "fixture.test")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("fixture.test")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    key_path.chmod(0o600)
    requests: list[Any] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            requests.append((self.path, dict(self.headers)))
            body = b'{"result":42}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port, cert_path, requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_actual_peer_and_hostname_verified_with_no_environment_proxy(
    tls_service: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    port, cert_path, requests = tls_service
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    policy = ConnectorPolicy(
        id="fixture",
        label="TLS fixture",
        provider="http",
        workspace_id=uuid4(),
        owner_user_id=uuid4(),
        base_url=f"https://fixture.test:{port}",
        allowed_operations=("http.get_json",),
        private_networks=("127.0.0.1/32",),
        auth_mode="none",
        token_kind="none",
    )

    def resolve(host: str, port: int, **options: Any) -> Any:
        return socket.getaddrinfo("127.0.0.1", port, type=socket.SOCK_STREAM)

    context = ssl.create_default_context(cafile=str(cert_path))
    transport = ConnectorHttpTransport(resolver=resolve, tls_context=context)
    response = transport.execute(
        RequestPlan("GET", "/status", query=(("q", "a b"),)),
        policy,
        auth_headers={"Authorization": "Bearer synthetic-fixture-token"},
    )
    assert response.value == {"result": 42} and response.status_code == 200
    assert requests[0][0] == "/status?q=a%20b"
    assert requests[0][1]["Host"] == f"fixture.test:{port}"
    assert requests[0][1]["Authorization"] == "Bearer synthetic-fixture-token"
    assert ipaddress.ip_address("127.0.0.1").is_loopback
    # Trusting the certificate never permits a different hostname.
    wrong = policy.model_copy(update={"base_url": f"https://wrong.test:{port}"})
    with pytest.raises(ConnectorError):
        transport.execute(RequestPlan("GET", "/status"), wrong)
    assert len(requests) == 1
    with pytest.raises(ConnectorError):
        ConnectorHttpTransport(resolver=resolve).execute(RequestPlan("GET", "/status"), policy)
    assert len(requests) == 1
