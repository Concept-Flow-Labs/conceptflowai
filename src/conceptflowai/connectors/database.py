"""Structured, parameterized database operations in one bounded trusted child.

No workflow can supply SQL, connection strings, driver options or credentials.
Optional database drivers are imported only inside the operation-specific child.
"""

from __future__ import annotations

import base64
import contextlib
import importlib.util
import math
import os
import re
import selectors
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from datetime import time as wall_time
from decimal import Decimal
from typing import Any
from uuid import UUID

import psutil
from pydantic import SecretStr

from conceptflowai.connectors.configuration import SQL_PROVIDERS, ConnectorPolicy
from conceptflowai.connectors.contracts import MAX_BINARY_BYTES, AdapterResult, ConnectorError
from conceptflowai.connectors.projection import sanitize_response
from conceptflowai.sandbox import SandboxError
from conceptflowai.sandbox.contract import decode_json, encode_json
from conceptflowai.workflows.documents import WorkflowDocumentError, _bounded

MYSQL_DRIVER = "pymysql" if sys.version_info >= (3, 15) else "mysql.connector"
POSTGRES_DIALECT = frozenset({"postgresql", "cockroachdb"})
MYSQL_DIALECT = frozenset({"mysql", "mariadb"})
DRIVERS = {
    "postgresql": "psycopg",
    "cockroachdb": "psycopg",
    "mysql": MYSQL_DRIVER,
    "mariadb": "pymysql",
    "oracle": "oracledb",
    "sqlite": "sqlite3",
    "sqlserver": "mssql_python",
    "mongodb": "pymongo",
    "redis": "redis",
}
MAX_REQUEST_BYTES = 524_288
MAX_RESPONSE_BYTES = 262_144
MAX_MEMORY_BYTES = 536_870_912
MAX_ROWS = 1000
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}\Z")
_OPERATORS = {"eq": "=", "ne": "<>", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}


def _object(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties) if required is None else required,
        "additionalProperties": False,
    }


def _text(maximum: int = 128) -> dict[str, Any]:
    return {"type": "string", "minLength": 1, "maxLength": maximum}


_FILTER = _object(
    {
        "column": _text(),
        "operator": {"type": "string", "enum": list(_OPERATORS)},
        "value_json": _text(65_536),
    }
)
_FILTERS = {"type": "array", "items": _FILTER, "maxItems": 20}
_SELECT_INPUT = _object(
    {
        "table": _text(257),
        "columns": {
            "type": "array",
            "items": _text(),
            "minItems": 1,
            "maxItems": 50,
            "uniqueItems": True,
        },
        "filters": _FILTERS,
        "limit": {"type": "integer", "minimum": 1, "maximum": MAX_ROWS},
    },
    ["table", "columns"],
)
_INSERT_INPUT = _object({"table": _text(257), "values_json": _text(65_536)})
_UPDATE_INPUT = _object(
    {"table": _text(257), "values_json": _text(65_536), "filters": {**_FILTERS, "minItems": 1}}
)
_SELECT_OUTPUT = _object(
    {
        "columns": {"type": "array", "items": {"type": "string"}, "maxItems": 50},
        "row_count": {"type": "integer", "minimum": 0, "maximum": MAX_ROWS},
        "truncated": {"type": "boolean"},
    }
)
_WRITE_OUTPUT = _object({"affected_rows": {"type": "integer", "minimum": 0, "maximum": 1}})
_DOCS = {
    "postgresql": "https://www.postgresql.org/docs/current/sql-select.html",
    "mysql": "https://dev.mysql.com/doc/refman/8.4/en/select.html",
    "sqlserver": "https://learn.microsoft.com/en-us/sql/t-sql/queries/select-transact-sql",
    "mariadb": "https://mariadb.com/docs/server/reference/sql-statements/data-manipulation/selecting-data/select",
    "cockroachdb": "https://www.cockroachlabs.com/docs/stable/select-clause",
    "oracle": "https://docs.oracle.com/en/database/oracle/oracle-database/23/sqlrf/SELECT.html",
    "sqlite": "https://www.sqlite.org/lang_select.html",
}
OPERATION_DESCRIPTORS: list[dict[str, Any]] = [
    {
        "operation_id": f"{provider}.{action}",
        "provider": provider,
        "label": f"{action.title()} approved table rows",
        "effect": "read" if action == "select" else "write",
        "input_schema": {"select": _SELECT_INPUT, "insert": _INSERT_INPUT, "update": _UPDATE_INPUT}[
            action
        ],
        "output_schema": _SELECT_OUTPUT if action == "select" else _WRITE_OUTPUT,
        "auth_modes": ["none" if provider == "sqlite" else "database"],
        "token_kinds": ["none" if provider == "sqlite" else "service"],
        "oauth_scopes": [],
        "resource_fields": ["tables"],
        "docs_url": _DOCS[provider],
        "description": (
            "No arbitrary SQL, joins, expressions, stored procedures, DDL or delete. "
            "Exact table/column allowlists and bound scalar values. Select defaults expose "
            "columns/count/truncation; declare typed rows fields in the output schema to "
            "consume cells. Decimals, large integers, dates, UUIDs and binary use lossless "
            "strings. Updates require primary-key equality and cannot alter that key."
        ),
        "pagination_notes": (
            "One bounded result up to 1000 rows; truncation explicitly signals additional rows. "
            "No offset/cursor traversal or hidden pagination."
        ),
        "replay_notes": (
            "Writes are atomic single-row transactions requiring action approval. A lost "
            "dispatched/commit response is uncertain and never automatically replayed."
        ),
        "limits": {"max_page_items": MAX_ROWS},
    }
    for provider in sorted(SQL_PROVIDERS)
    for action in (("select",) if provider == "sqlite" else ("select", "insert", "update"))
]


@dataclass(frozen=True)
class DatabasePlan:
    provider: str
    operation_id: str
    statement: str = field(repr=False)
    parameters: tuple[Any, ...] = field(repr=False)
    write: bool
    columns: tuple[str, ...] = field(default=(), repr=False)
    row_limit: int = MAX_ROWS


def _identifier(value: Any) -> str:
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise ConnectorError("CONNECTOR_IDENTIFIER_INVALID")
    return value


def _quote(value: str, provider: str) -> str:
    selected = _identifier(value)
    return (
        f"`{selected}`"
        if provider in MYSQL_DIALECT
        else f"[{selected}]"
        if provider == "sqlserver"
        else f'"{selected}"'
    )


def _table(value: Any, policy: ConnectorPolicy) -> tuple[str, str]:
    if not isinstance(value, str) or len(value) > 257:
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    policy.require_resource("tables", value)
    parts = value.split(".")
    if len(parts) > 2:
        raise ConnectorError("CONNECTOR_IDENTIFIER_INVALID")
    if policy.provider == "sqlite":
        if len(parts) != 1 or value.lower().startswith(("sqlite_", "pragma_")):
            raise ConnectorError("CONNECTOR_IDENTIFIER_INVALID")
        parts.insert(0, "main")
    elif len(parts) == 1 and policy.database_schema:
        parts.insert(0, policy.database_schema)
    return value, ".".join(_quote(part, policy.provider) for part in parts)


def _json(value: Any) -> Any:
    try:
        if not isinstance(value, str) or not 0 < len(value.encode("utf-8")) <= 65_536:
            raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
        result = decode_json(value.encode(), 65_536, "CONNECTOR_ARGUMENT_INVALID")
        _bounded(result)
        return result
    except (
        SandboxError,
        WorkflowDocumentError,
        ValueError,
        TypeError,
        RecursionError,
        UnicodeError,
    ):
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID") from None


def _scalar(value: Any) -> bool:
    return value is None or type(value) in {str, int, float, bool}


def _field(value: Any, table: str, policy: ConnectorPolicy) -> str:
    selected = _identifier(value)
    if not policy.permits_field(table, selected):
        raise ConnectorError("CONNECTOR_FIELD_FORBIDDEN")
    return _quote(selected, policy.provider)


def plan(operation_id: str, args: dict[str, Any], policy: ConnectorPolicy) -> DatabasePlan:
    policy.require_operation(operation_id)
    provider, _, action = operation_id.partition(".")
    if (
        provider != policy.provider
        or provider not in SQL_PROVIDERS
        or action not in {"select", "insert", "update"}
        or (provider == "sqlite" and (policy.auth_mode != "none" or action != "select"))
        or (provider != "sqlite" and policy.auth_mode != "database")
    ):
        raise ConnectorError("CONNECTOR_POLICY_MISMATCH")
    required = (
        {"table", "columns"}
        if action == "select"
        else {"table", "values_json"}
        if action == "insert"
        else {"table", "values_json", "filters"}
    )
    optional = {"filters", "limit"} if action == "select" else set()
    if not isinstance(args, dict) or not required <= set(args) or set(args) - required - optional:
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    table, quoted_table = _table(args["table"], policy)

    def slot(group: str, index: int) -> str:
        if provider == "oracle":
            return f":{group}{index}"
        return "?" if provider in {"sqlite", "sqlserver"} else "%s"

    filters = args.get("filters", [])
    if not isinstance(filters, list) or len(filters) > 20:
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    predicates: list[str] = []
    parameters: list[Any] = []
    primary_value = False
    for selected in filters:
        if (
            not isinstance(selected, dict)
            or set(selected) != {"column", "operator", "value_json"}
            or not isinstance(selected["operator"], str)
            or selected["operator"] not in _OPERATORS
        ):
            raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
        column = _field(selected["column"], table, policy)
        value = _json(selected["value_json"])
        if not _scalar(value):
            raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
        if (
            selected["column"] == policy.primary_keys.get(table)
            and selected["operator"] == "eq"
            and value is not None
        ):
            primary_value = True
        if value is None:
            if selected["operator"] not in {"eq", "ne"}:
                raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
            predicates.append(
                column + (" IS NULL" if selected["operator"] == "eq" else " IS NOT NULL")
            )
        else:
            predicates.append(
                f"{column} {_OPERATORS[selected['operator']]} {slot('filter', len(parameters))}"
            )
            parameters.append(value)
    where = " WHERE " + " AND ".join(predicates) if predicates else ""
    if action == "select":
        columns = args["columns"]
        limit = args.get("limit", 100)
        if (
            not isinstance(columns, list)
            or not 1 <= len(columns) <= 50
            or any(not isinstance(column, str) for column in columns)
            or len(set(columns)) != len(columns)
            or type(limit) is not int
            or not 1 <= limit <= MAX_ROWS
        ):
            raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
        selected_columns = ",".join(_field(name, table, policy) for name in columns)
        if provider == "sqlserver":
            statement = f"SELECT TOP (?) {selected_columns} FROM {quoted_table}{where}"
            parameters.insert(0, limit + 1)
        else:
            limit_clause = (
                "FETCH FIRST :row_limit ROWS ONLY"
                if provider == "oracle"
                else f"LIMIT {slot('', 0)}"
            )
            statement = f"SELECT {selected_columns} FROM {quoted_table}{where} {limit_clause}"
            parameters.append(limit + 1)
        return DatabasePlan(
            provider, operation_id, statement, tuple(parameters), False, tuple(columns), limit
        )
    values = _json(args["values_json"])
    if (
        not isinstance(values, dict)
        or not 1 <= len(values) <= 50
        or any(not _scalar(value) for value in values.values())
    ):
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    names = sorted(values)
    quoted = [_field(name, table, policy) for name in names]
    slots = [slot("value", index) for index in range(len(names))]
    if action == "insert":
        statement = f"INSERT INTO {quoted_table} ({','.join(quoted)}) VALUES ({','.join(slots)})"
        return DatabasePlan(
            provider, operation_id, statement, tuple(values[name] for name in names), True
        )
    if not filters or not primary_value or not policy.primary_keys.get(table):
        raise ConnectorError("CONNECTOR_PRIMARY_KEY_REQUIRED")
    if policy.primary_keys[table] in values:
        raise ConnectorError("CONNECTOR_PRIMARY_KEY_IMMUTABLE")
    assignments = ",".join(f"{name}={binding}" for name, binding in zip(quoted, slots, strict=True))
    statement = f"UPDATE {quoted_table} SET {assignments}{where}"
    return DatabasePlan(
        provider,
        operation_id,
        statement,
        tuple(values[name] for name in names) + tuple(parameters),
        True,
    )


def normalize_cell(value: Any, depth: int = 0) -> Any:
    if depth > 32:
        raise ConnectorError("CONNECTOR_OUTPUT_LIMIT")
    if value is None or type(value) in {str, bool}:
        return value
    if type(value) is int:
        return value if abs(value) <= 9_007_199_254_740_991 else str(value)
    if type(value) is float:
        if not math.isfinite(value):
            raise ConnectorError("CONNECTOR_OUTPUT_INVALID")
        return str(value) if value.is_integer() and abs(value) > 9_007_199_254_740_991 else value
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ConnectorError("CONNECTOR_OUTPUT_INVALID")
        return str(value)
    if isinstance(value, (date, datetime, wall_time)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        data = bytes(value)
        if len(data) > MAX_BINARY_BYTES:
            raise ConnectorError("CONNECTOR_OUTPUT_LIMIT")
        return base64.b64encode(data).decode("ascii")
    if isinstance(value, list):
        return [normalize_cell(child, depth + 1) for child in value]
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        return {key: normalize_cell(child, depth + 1) for key, child in value.items()}
    raise ConnectorError("CONNECTOR_OUTPUT_INVALID")


def result_rows(selected: DatabasePlan, rows: list[Any], columns: list[str]) -> dict[str, Any]:
    if selected.write or tuple(columns) != selected.columns or len(rows) > selected.row_limit + 1:
        raise ConnectorError("CONNECTOR_OUTPUT_INVALID")
    if any(len(row) != len(columns) for row in rows):
        raise ConnectorError("CONNECTOR_OUTPUT_INVALID")
    result = {
        "columns": columns,
        "rows": [
            {name: normalize_cell(value) for name, value in zip(columns, row, strict=True)}
            for row in rows[: selected.row_limit]
        ],
        "row_count": min(len(rows), selected.row_limit),
        "truncated": len(rows) > selected.row_limit,
    }
    try:
        _bounded(result)
        encode_json(result, MAX_RESPONSE_BYTES, "CONNECTOR_OUTPUT_LIMIT")
    except (WorkflowDocumentError, SandboxError, ValueError, TypeError, RecursionError):
        raise ConnectorError("CONNECTOR_OUTPUT_LIMIT") from None
    return result


def driver_available(provider: str) -> bool:
    module = DRIVERS.get(provider)
    if module is None:
        return False
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError, AttributeError):
        return False


def validate_arguments(operation_id: str, args: dict[str, Any], policy: ConnectorPolicy) -> None:
    if policy.provider in {"redis", "mongodb"}:
        adapter = importlib.import_module(f"conceptflowai.connectors.{policy.provider}")
        adapter.plan(operation_id, args, policy)
    else:
        plan(operation_id, args, policy)


def _credentials(policy: ConnectorPolicy, secret: str) -> dict[str, str]:
    if policy.provider == "sqlite" and secret == "":
        return {}
    try:
        encoded_secret = secret.encode("utf-8")
        if not 0 < len(encoded_secret) <= 65_536:
            raise ConnectorError("CONNECTOR_CREDENTIAL_INVALID")
        credentials = decode_json(encoded_secret, 65_536, "CONNECTOR_CREDENTIAL_INVALID")
    except (SandboxError, UnicodeError):
        raise ConnectorError("CONNECTOR_CREDENTIAL_INVALID") from None
    required = {"username", "password"}
    allowed = required | {"ca_file", "auth_plugin"}
    if not isinstance(credentials, dict) or not required <= credentials.keys() <= allowed:
        raise ConnectorError("CONNECTOR_CREDENTIAL_INVALID")
    for key, value in credentials.items():
        if (
            not isinstance(value, str)
            or not value
            or len(value) > (65_536 if key == "password" else 4096)
            or any(ord(char) < 32 or ord(char) == 127 for char in value)
        ):
            raise ConnectorError("CONNECTOR_CREDENTIAL_INVALID")
    plugin = credentials.get("auth_plugin")
    if plugin is not None and (
        plugin not in {"caching_sha2_password", "mysql_native_password"}
        or (policy.provider == "mariadb" and plugin != "mysql_native_password")
    ):
        raise ConnectorError("CONNECTOR_CREDENTIAL_INVALID")
    return credentials


def _child_request(
    operation_id: str, args: dict[str, Any], policy: ConnectorPolicy, credential: str | SecretStr
) -> bytes:
    validate_arguments(operation_id, args, policy)
    secret = credential.get_secret_value() if isinstance(credential, SecretStr) else credential
    if not isinstance(secret, str):
        raise ConnectorError("CONNECTOR_CREDENTIAL_INVALID")
    credentials = _credentials(policy, secret)
    # One exact operation/resource reaches this child, never the broker's other accounts/grants.
    group, argument = {"redis": ("keys", "key"), "mongodb": ("collections", "collection")}.get(
        policy.provider, ("tables", "table")
    )
    resource = args[argument]
    narrowed = policy.model_copy(
        update={
            "allowed_operations": (operation_id,),
            "allowed_resource_ids": {group: (resource,)},
            "allowed_fields": {resource: policy.allowed_fields.get(resource, ())},
            "primary_keys": {resource: policy.primary_keys[resource]}
            if group == "tables" and resource in policy.primary_keys
            else {},
        }
    )
    try:
        return encode_json(
            {
                "operation_id": operation_id,
                "arguments": args,
                "policy": narrowed.model_dump(mode="json"),
                "credential": credentials,
                "parent_pid": os.getpid(),
            },
            MAX_REQUEST_BYTES,
            "CONNECTOR_ARGUMENT_INVALID",
        )
    except SandboxError:
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID") from None


def _reap_after_kill(process: subprocess.Popen[bytes]) -> None:
    # Retain only a process handle after SIGKILL, never the invocation or secret.
    process.wait()


def run_child(
    payload: bytes, *, timeout_seconds: float, cancelled: Callable[[], bool] | None = None
) -> Any:
    process: subprocess.Popen[bytes] | None = None
    dispatched_write = False
    result_ready = False
    if cancelled and cancelled():
        raise ConnectorError("CONNECTOR_CANCELLED")
    try:
        request = decode_json(payload, MAX_REQUEST_BYTES, "CONNECTOR_ARGUMENT_INVALID")
        if not isinstance(request, dict):
            raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
        dispatched_write = is_write(str(request.get("operation_id", "")))
        process = subprocess.Popen(
            [sys.executable, "-I", "-B", "-m", "conceptflowai.connectors.db_child"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={"PATH": "/usr/local/bin:/usr/bin:/bin", "LC_ALL": "C.UTF-8"},
            cwd="/",
            close_fds=True,
            start_new_session=True,
        )
        assert process.stdin and process.stdout and process.stderr
        deadline = time.monotonic() + timeout_seconds
        output = bytearray()
        offset = errors = 0
        observed = psutil.Process(process.pid)
        with selectors.DefaultSelector() as streams:
            for stream, event, name in (
                (process.stdin, selectors.EVENT_WRITE, "input"),
                (process.stdout, selectors.EVENT_READ, "output"),
                (process.stderr, selectors.EVENT_READ, "error"),
            ):
                os.set_blocking(stream.fileno(), False)
                streams.register(stream, event, name)
            while streams.get_map():
                if cancelled and cancelled():
                    raise ConnectorError("CONNECTOR_CANCELLED", outcome_unknown=dispatched_write)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ConnectorError("CONNECTOR_TIMEOUT", outcome_unknown=dispatched_write)
                try:
                    if process.poll() is None and observed.memory_info().rss > MAX_MEMORY_BYTES:
                        raise ConnectorError(
                            "CONNECTOR_MEMORY_LIMIT", outcome_unknown=dispatched_write
                        )
                except psutil.NoSuchProcess:
                    pass
                for key, _ in streams.select(min(0.02, remaining)):
                    if key.data == "input":
                        if offset >= len(payload):
                            streams.unregister(key.fileobj)
                            process.stdin.close()
                        else:
                            try:
                                offset += os.write(key.fd, payload[offset : offset + 8192])
                            except BrokenPipeError:
                                streams.unregister(key.fileobj)
                                process.stdin.close()
                    else:
                        chunk = os.read(key.fd, 8192)
                        if not chunk:
                            streams.unregister(key.fileobj)
                        elif key.data == "output":
                            output.extend(chunk)
                            if len(output) > MAX_RESPONSE_BYTES + 1024:
                                raise ConnectorError(
                                    "CONNECTOR_OUTPUT_LIMIT", outcome_unknown=dispatched_write
                                )
                        else:
                            errors += len(chunk)
                            if errors > 16_384:
                                raise ConnectorError(
                                    "CONNECTOR_OUTPUT_LIMIT", outcome_unknown=dispatched_write
                                )
            if process.wait(timeout=max(0.01, deadline - time.monotonic())) != 0:
                raise ConnectorError("CONNECTOR_CHILD_FAILED", outcome_unknown=dispatched_write)
        reply = decode_json(bytes(output), MAX_RESPONSE_BYTES + 1024, "CONNECTOR_OUTPUT_INVALID")
        if not isinstance(reply, dict) or type(reply.get("ok")) is not bool:
            raise ConnectorError("CONNECTOR_OUTPUT_INVALID", outcome_unknown=dispatched_write)
        if reply["ok"] and set(reply) == {"ok", "value"}:
            result_ready = True
            return reply["value"]
        if (
            not reply["ok"]
            and set(reply) == {"ok", "code", "outcome_unknown"}
            and isinstance(reply["code"], str)
            and type(reply["outcome_unknown"]) is bool
        ):
            raise ConnectorError(reply["code"], outcome_unknown=reply["outcome_unknown"])
        raise ConnectorError("CONNECTOR_OUTPUT_INVALID", outcome_unknown=dispatched_write)
    except ConnectorError:
        raise
    except (OSError, ValueError, psutil.Error, subprocess.SubprocessError, SandboxError):
        raise ConnectorError("CONNECTOR_CHILD_FAILED", outcome_unknown=dispatched_write) from None
    finally:
        if process is not None:
            if process.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
            stopped = True
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                stopped = False
                threading.Thread(
                    target=_reap_after_kill,
                    args=(process,),
                    daemon=True,
                    name="conceptflowai-database-reaper",
                ).start()
            for remaining_stream in (process.stdin, process.stdout, process.stderr):
                if remaining_stream is not None:
                    remaining_stream.close()
            if not stopped and result_ready:
                raise ConnectorError(
                    "CONNECTOR_CHILD_REAP_FAILED", outcome_unknown=dispatched_write
                )


def is_write(operation_id: str) -> bool:
    return operation_id.rpartition(".")[2] not in {"select", "find", "get"}


def execute(
    operation_id: str,
    args: dict[str, Any],
    policy: ConnectorPolicy,
    credential: str | SecretStr,
    *,
    cancelled: Callable[[], bool] | None = None,
) -> AdapterResult:
    if not driver_available(policy.provider):
        raise ConnectorError("CONNECTOR_DRIVER_UNAVAILABLE")
    payload = _child_request(operation_id, args, policy, credential)
    result = run_child(payload, timeout_seconds=policy.timeout_seconds, cancelled=cancelled)
    if is_write(operation_id):
        if (
            not isinstance(result, dict)
            or set(result) != {"affected_rows"}
            or type(result["affected_rows"]) is not int
            or not 0 <= result["affected_rows"] <= 1
        ):
            raise ConnectorError("CONNECTOR_OUTPUT_INVALID", outcome_unknown=True)
    else:
        if not isinstance(result, dict):
            raise ConnectorError("CONNECTOR_OUTPUT_INVALID")
        fields = {
            "mongodb": {"documents", "document_count", "truncated"},
            "redis": {"found", "value"} if result.get("found") is True else {"found"},
        }.get(policy.provider, {"columns", "rows", "row_count", "truncated"})
        if set(result) != fields:
            raise ConnectorError("CONNECTOR_OUTPUT_INVALID")
    return AdapterResult(sanitize_response(result))
