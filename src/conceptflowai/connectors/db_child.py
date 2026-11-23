"""One trusted DB operation with no inherited application environment or user SQL.

This is trusted driver isolation, not a sandbox for user-generated Python.
"""

from __future__ import annotations

import contextlib
import importlib
import ipaddress
import json
import math
import os
import re
import socket
import ssl
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Never, cast
from urllib.parse import urlsplit

_PORTS = {
    "postgresql": 5432,
    "cockroachdb": 26257,
    "mysql": 3306,
    "mariadb": 3306,
    "sqlserver": 1433,
    "oracle": 1521,
    "mongodb": 27017,
    "redis": 6379,
}


def _endpoint(policy: Any) -> tuple[str, int, str]:
    from conceptflowai.connectors.contracts import ConnectorError

    parsed = urlsplit(policy.base_url)
    host = policy.database_host or parsed.hostname
    port = policy.database_port or parsed.port or _PORTS[policy.provider]
    if (
        not isinstance(host, str)
        or not host
        or any(char in host for char in "\\/@?#;\r\n\x00")
        or len(host) > 253
        or not isinstance(policy.database_name, str)
    ):
        raise ConnectorError("CONNECTOR_DATABASE_NOT_CONFIGURED")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if any(
            char not in "abcdefghijklmnopqrstuvwxyz0123456789.-" for char in host
        ) or host.endswith("."):
            raise ConnectorError("CONNECTOR_DATABASE_NOT_CONFIGURED") from None
    else:
        if host != address.compressed:
            raise ConnectorError("CONNECTOR_DATABASE_NOT_CONFIGURED")
    return host, port, policy.database_name


@contextlib.contextmanager
def _pinned_dns(
    host: str, port: int, address: str, *, single_connection: bool = False
) -> Iterator[None]:
    # Called only inside this one-operation child, never in the API or broker.
    original = socket.getaddrinfo
    original_connect = socket.create_connection
    numeric = ipaddress.ip_address(address)
    started = False

    def pinned(name: Any, service: Any, *args: Any, **kwargs: Any) -> list[Any]:
        if name not in {host, address} or str(service) != str(port):
            raise OSError("DB destination is not approved")
        family = socket.AF_INET6 if numeric.version == 6 else socket.AF_INET
        endpoint: Any = (address, port, 0, 0) if numeric.version == 6 else (address, port)
        return [(family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", endpoint)]

    socket.getaddrinfo = cast(Any, pinned)
    if single_connection:
        # Oracle Thin starts a new socket when a listener redirects it. Restrict this
        # profile to its first verified TCPS connection, even for same-host redirects.
        def connect_once(*args: Any, **kwargs: Any) -> socket.socket:
            nonlocal started
            if started:
                raise OSError("DB redirects are not approved")
            started = True
            return original_connect(*args, **kwargs)

        socket.create_connection = connect_once
    try:
        yield
    finally:
        socket.getaddrinfo = original
        if single_connection:
            socket.create_connection = original_connect


def _connect_pymysql(
    driver: Any,
    credential: dict[str, str],
    options: dict[str, Any],
    timeout: int,
    *,
    default_plugin: str = "caching_sha2_password",
) -> Any:
    from conceptflowai.connectors.contracts import ConnectorError

    plugin = credential.get("auth_plugin", default_plugin)

    class Connection(driver.Connection):  # type: ignore[misc]
        # PyMySQL negotiates the server's chosen mechanism by default. Keep the
        # account's selected mechanism for both the first reply and any switch.
        def _request_authentication(self) -> None:
            self._auth_plugin_name = plugin
            super()._request_authentication()

        def _get_auth_plugin_handler(self, plugin_name: bytes) -> None:
            if plugin_name != plugin.encode("ascii"):
                raise ConnectorError("CONNECTOR_AUTH_PLUGIN_MISMATCH")
            return None  # Use PyMySQL's built-in handler for this approved plugin.

    context = ssl.create_default_context(cafile=credential.get("ca_file"))
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.maximum_version = ssl.TLSVersion.TLSv1_3
    return Connection(
        **options,
        password=credential["password"].encode("utf-8"),
        connect_timeout=timeout,
        ssl=context,
        local_infile=False,
    )


def _connect(
    policy: Any, credential: dict[str, str], address: str, host: str, port: int, database: str
) -> Any:
    from conceptflowai.connectors.contracts import ConnectorError
    from conceptflowai.connectors.database import DRIVERS, MYSQL_DIALECT, POSTGRES_DIALECT

    timeout = max(1, math.ceil(min(5, policy.timeout_seconds)))
    statement_seconds = max(1, math.ceil(policy.timeout_seconds))
    if policy.provider in POSTGRES_DIALECT:
        try:
            driver = importlib.import_module("psycopg")
        except ImportError:
            raise ConnectorError("CONNECTOR_DRIVER_UNAVAILABLE") from None
        return driver.connect(
            host=host,
            hostaddr=address,
            port=port,
            dbname=database,
            user=credential["username"],
            password=credential["password"],
            autocommit=False,
            connect_timeout=timeout,
            sslmode="verify-full",
            sslrootcert=credential.get("ca_file", "system"),
            sslcertmode="disable",
            gssencmode="disable",
            options=(
                f"-c statement_timeout={statement_seconds * 1000} "
                f"-c lock_timeout={min(5000, statement_seconds * 1000)}"
            ),
        )
    if policy.provider in MYSQL_DIALECT:
        module = DRIVERS[policy.provider]
        mariadb = policy.provider == "mariadb"
        with _pinned_dns(host, port, address):
            try:
                driver = importlib.import_module(module)
            except ImportError:
                raise ConnectorError("CONNECTOR_DRIVER_UNAVAILABLE") from None
            options = {
                "host": host,
                "port": port,
                "database": database,
                "user": credential["username"],
                "autocommit": False,
                "read_timeout": statement_seconds,
                "write_timeout": statement_seconds,
                "init_command": _mysql_limits(statement_seconds, mariadb=mariadb),
            }
            if module == "pymysql":
                return _connect_pymysql(
                    driver,
                    credential,
                    options,
                    timeout,
                    default_plugin="mysql_native_password" if mariadb else "caching_sha2_password",
                )
            return driver.connect(
                **options,
                password=credential["password"],
                use_pure=True,
                connection_timeout=timeout,
                ssl_disabled=False,
                ssl_verify_cert=True,
                ssl_verify_identity=True,
                ssl_ca=credential.get("ca_file"),
                tls_versions=["TLSv1.2", "TLSv1.3"],
                auth_plugin=credential.get("auth_plugin", "caching_sha2_password"),
            )
    if policy.provider == "sqlserver":
        try:
            driver = importlib.import_module("mssql_python")
        except ImportError:
            raise ConnectorError("CONNECTOR_DRIVER_UNAVAILABLE") from None

        def quoted(value: str) -> str:
            return "{" + value.replace("}", "}}") + "}"

        server = f"tcp:[{address}],{port}" if ":" in address else f"tcp:{address},{port}"
        settings = {
            "Server": server,
            "Database": database,
            "UID": credential["username"],
            "PWD": credential["password"],
            "Encrypt": "yes",
            "TrustServerCertificate": "no",
            "HostnameInCertificate": host,
            "Authentication": "SqlPassword",
            "ConnectRetryCount": "0",
        }
        if "ca_file" in credential:
            settings["ServerCertificate"] = credential["ca_file"]
        connection = driver.connect(
            ";".join(key + "=" + quoted(value) for key, value in settings.items()),
            timeout=timeout,
            autocommit=False,
        )
        connection.timeout = statement_seconds
        return connection
    if policy.provider == "oracle":
        try:
            driver = importlib.import_module("oracledb")
        except ImportError:
            raise ConnectorError("CONNECTOR_DRIVER_UNAVAILABLE") from None
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", database):
            raise ConnectorError("CONNECTOR_DATABASE_NOT_CONFIGURED")
        context = ssl.create_default_context(cafile=credential.get("ca_file"))
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        driver.defaults.fetch_decimals = True
        driver.defaults.fetch_lobs = False
        with _pinned_dns(host, port, address, single_connection=True):
            connection = driver.connect(
                user=credential["username"],
                password=credential["password"],
                host=host,
                port=port,
                service_name=database,
                protocol="tcps",
                ssl_context=context,
                ssl_server_dn_match=True,
                use_tcp_fast_open=False,
                retry_count=0,
                tcp_connect_timeout=timeout,
            )
        connection.call_timeout = statement_seconds * 1000
        return connection
    raise ConnectorError("CONNECTOR_PROVIDER_UNKNOWN")


def _mysql_limits(seconds: int, *, mariadb: bool) -> str:
    statement = (
        f"max_statement_time={seconds}" if mariadb else f"MAX_EXECUTION_TIME={seconds * 1000}"
    )
    return f"SET SESSION {statement}, innodb_lock_wait_timeout={min(5, seconds)}"


def _open_sqlite(policy: Any, table: str) -> Any:
    import sqlite3

    from conceptflowai.connectors.contracts import ConnectorError

    path = Path(policy.database_name or "")
    if not path.is_absolute() or not path.is_file():
        raise ConnectorError("CONNECTOR_DATABASE_NOT_CONFIGURED")
    connection = sqlite3.connect(
        path.as_uri() + "?mode=ro&immutable=1",
        uri=True,
        timeout=min(5, policy.timeout_seconds),
    )
    try:
        connection.setconfig(sqlite3.SQLITE_DBCONFIG_TRUSTED_SCHEMA, False)
        connection.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DML, False)
        connection.execute("PRAGMA temp_store=MEMORY")
        if not any(
            schema == "main" and name == table and kind == "table"
            for schema, name, kind, *_ in connection.execute("PRAGMA table_list")
        ):
            raise ConnectorError("CONNECTOR_RESOURCE_FORBIDDEN")

        def authorize(
            action: int,
            name: str | None,
            column: str | None,
            schema: str | None,
            source: str | None,
        ) -> int:
            if action == sqlite3.SQLITE_SELECT or (
                action == sqlite3.SQLITE_READ
                and source is None
                and schema == "main"
                and name == table
                and column is not None
                and policy.permits_field(table, column)
            ):
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY

        connection.set_authorizer(authorize)
    except BaseException:
        connection.close()
        raise
    return connection


def _run_nosql(
    policy: Any,
    operation_id: str,
    args: dict[str, Any],
    credential: dict[str, str],
    host: str,
    port: int,
    database: str,
) -> dict[str, Any]:
    from conceptflowai.connectors import mongodb, redis
    from conceptflowai.connectors.contracts import ConnectorError
    from conceptflowai.connectors.database import is_write

    timeout = min(5, policy.timeout_seconds)
    try:
        driver = importlib.import_module({"mongodb": "pymongo", "redis": "redis"}[policy.provider])
    except ImportError:
        raise ConnectorError("CONNECTOR_DRIVER_UNAVAILABLE") from None
    action = operation_id.rpartition(".")[2]
    login = {"username": credential["username"], "password": credential["password"]}
    if policy.provider == "mongodb":
        selected = mongodb.plan(operation_id, args, policy)
        ca = {"tlsCAFile": credential["ca_file"]} if "ca_file" in credential else {}
        client = driver.MongoClient(
            host=host,
            port=port,
            **login,
            **ca,
            authSource=database,
            authMechanism="SCRAM-SHA-256",
            directConnection=True,
            tls=True,
            tlsAllowInvalidCertificates=False,
            tlsAllowInvalidHostnames=False,
            retryReads=False,
            retryWrites=False,
            w=1,
            serverSelectionTimeoutMS=max(1, math.ceil(timeout * 1000)),
            timeoutMS=max(1, math.ceil(policy.timeout_seconds * 1000)),
            tz_aware=True,
            connect=False,
        )
        with client:
            collection = client[database][selected.collection]
            try:
                return mongodb.run(
                    action,
                    selected,
                    collection,
                    timeout_ms=max(1, math.ceil(policy.timeout_seconds * 1000)),
                )
            except Exception as error:
                _nosql_failure(error, write=is_write(operation_id))
    if not re.fullmatch(r"0|[1-9][0-9]{0,4}", database) or int(database) > 65535:
        raise ConnectorError("CONNECTOR_DATABASE_NOT_CONFIGURED")
    retry = importlib.import_module("redis.retry")
    backoff = importlib.import_module("redis.backoff")
    with driver.Redis(
        host=host,
        port=port,
        db=int(database),
        **login,
        ssl=True,
        ssl_ca_certs=credential.get("ca_file"),
        ssl_cert_reqs="required",
        ssl_check_hostname=True,
        ssl_min_version=ssl.TLSVersion.TLSv1_2,
        socket_timeout=policy.timeout_seconds,
        socket_connect_timeout=timeout,
        retry=retry.Retry(backoff.NoBackoff(), 0),
    ) as client:
        try:
            return redis.run(action, args, client)
        except Exception as error:
            _nosql_failure(error, write=is_write(operation_id))


def _nosql_failure(error: Exception, *, write: bool) -> Never:
    from conceptflowai.connectors.contracts import ConnectorError

    code = error.code if isinstance(error, ConnectorError) else "CONNECTOR_DATABASE_FAILED"
    raise ConnectorError(code, outcome_unknown=write) from None


def perform_operation(
    request: Any,
    *,
    connect: Callable[..., Any] | None = None,
    resolver: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    from conceptflowai.connectors.configuration import ConnectorPolicy
    from conceptflowai.connectors.contracts import ConnectorError
    from conceptflowai.connectors.database import (
        MAX_REQUEST_BYTES,
        MYSQL_DIALECT,
        POSTGRES_DIALECT,
        _child_request,
        plan,
        result_rows,
    )
    from conceptflowai.connectors.transport import resolve_destination
    from conceptflowai.sandbox.contract import decode_json

    connection = cursor = None
    sent = write = rolled_back = False
    try:
        if not isinstance(request, dict) or set(request) != {
            "operation_id",
            "arguments",
            "policy",
            "credential",
            "parent_pid",
        }:
            raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
        policy = ConnectorPolicy.model_validate(request["policy"])
        # Reconstruct the closed parent request and compile the structured SQL again.
        secret = request["credential"]
        encoded = _child_request(
            request["operation_id"],
            request["arguments"],
            policy,
            ""
            if secret == {} and policy.provider == "sqlite"
            else json.dumps(secret, ensure_ascii=False, allow_nan=False),
        )
        checked = decode_json(encoded, MAX_REQUEST_BYTES, "CONNECTOR_ARGUMENT_INVALID")
        operation_id, args = checked["operation_id"], checked["arguments"]
        if policy.provider == "sqlite":
            connection = _open_sqlite(policy, args["table"])
        else:
            host, port, database = _endpoint(policy)
            addresses = resolve_destination(
                host, port, policy.private_networks, resolver=resolver or socket.getaddrinfo
            )
            if policy.provider in {"mongodb", "redis"}:
                with _pinned_dns(host, port, addresses[0]):
                    value = _run_nosql(
                        policy, operation_id, args, checked["credential"], host, port, database
                    )
                return {"ok": True, "value": value}
            connection = (connect or _connect)(
                policy, checked["credential"], addresses[0], host, port, database
            )
        selected = plan(operation_id, args, policy)
        write = selected.write
        cursor = connection.cursor()
        if policy.provider == "sqlserver":
            lock_ms = min(5000, max(1, math.ceil(policy.timeout_seconds * 1000)))
            cursor.execute(f"SET LOCK_TIMEOUT {lock_ms}")
        if not write:
            if policy.provider in POSTGRES_DIALECT or policy.provider == "oracle":
                cursor.execute("SET TRANSACTION READ ONLY")
            elif policy.provider in MYSQL_DIALECT:
                cursor.execute("START TRANSACTION READ ONLY")
        sent = True
        cursor.execute(selected.statement, selected.parameters)
        if write:
            affected = cursor.rowcount
            if type(affected) is not int or not 0 <= affected <= 1:
                connection.rollback()
                rolled_back = True
                raise ConnectorError("CONNECTOR_WRITE_LIMIT")
            connection.commit()
            return {"ok": True, "value": {"affected_rows": affected}}
        description = cursor.description
        if not isinstance(description, (tuple, list)) or any(
            not isinstance(item[0], str) for item in description
        ):
            raise ConnectorError("CONNECTOR_OUTPUT_INVALID")
        rows = cursor.fetchmany(selected.row_limit + 1)
        result = result_rows(selected, list(rows), [item[0] for item in description])
        connection.rollback()
        return {"ok": True, "value": result}
    except ConnectorError as error:
        return {
            "ok": False,
            "code": error.code,
            "outcome_unknown": error.outcome_unknown or (write and sent and not rolled_back),
        }
    except Exception:
        return {
            "ok": False,
            "code": "CONNECTOR_DATABASE_FAILED",
            "outcome_unknown": write and sent and not rolled_back,
        }
    finally:
        if connection is not None:
            with contextlib.suppress(Exception):
                connection.rollback()
        if cursor is not None:
            with contextlib.suppress(Exception):
                cursor.close()
        if connection is not None:
            with contextlib.suppress(Exception):
                connection.close()


def main() -> int:
    original = os.dup(1)
    reply: dict[str, Any] = {"ok": False, "code": "CONNECTOR_CHILD_FAILED", "outcome_unknown": True}
    try:
        raw = sys.stdin.buffer.read(524_289)
        os.environ.clear()
        from conceptflowai.process_safety import silence_output, watch_parent

        silence_output()
        from conceptflowai.connectors.database import (
            MAX_MEMORY_BYTES,
            MAX_REQUEST_BYTES,
            MAX_RESPONSE_BYTES,
        )
        from conceptflowai.sandbox.contract import decode_json, encode_json

        request = decode_json(raw, MAX_REQUEST_BYTES, "CONNECTOR_ARGUMENT_INVALID")
        if (
            not isinstance(request, dict)
            or type(request.get("parent_pid")) is not int
            or request["parent_pid"] != os.getppid()
        ):
            raise ValueError
        threading.Thread(target=watch_parent, args=(request["parent_pid"],), daemon=True).start()
        import resource

        if sys.platform.startswith("linux"):
            resource.setrlimit(resource.RLIMIT_AS, (MAX_MEMORY_BYTES, MAX_MEMORY_BYTES))
        resource.setrlimit(resource.RLIMIT_CPU, (32, 32))
        reply = perform_operation(request)
        encoded = encode_json(reply, MAX_RESPONSE_BYTES + 1024, "CONNECTOR_OUTPUT_LIMIT")
    except BaseException:
        encoded = b'{"ok":false,"code":"CONNECTOR_CHILD_FAILED","outcome_unknown":true}'
    try:
        with os.fdopen(original, "wb") as stream:
            stream.write(encoded)
    except BaseException:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
