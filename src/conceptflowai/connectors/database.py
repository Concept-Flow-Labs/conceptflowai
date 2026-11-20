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

from conceptflowai.connectors.configuration import ConnectorPolicy
from conceptflowai.connectors.contracts import MAX_BINARY_BYTES, AdapterResult, ConnectorError
from conceptflowai.connectors.projection import sanitize_response
from conceptflowai.sandbox import SandboxError
from conceptflowai.sandbox.contract import decode_json, encode_json
from conceptflowai.workflows.documents import WorkflowDocumentError, _bounded

PROVIDERS = frozenset({"postgresql", "mysql", "sqlserver"})
MYSQL_DRIVER = "pymysql" if sys.version_info >= (3, 15) else "mysql.connector"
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
        "auth_modes": ["database"],
        "token_kinds": ["service"],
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
    for provider in sorted(PROVIDERS)
    for action in ("select", "insert", "update")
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
        if provider == "mysql"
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
    if len(parts) == 1 and policy.database_schema:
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
        or provider not in PROVIDERS
        or action not in {"select", "insert", "update"}
        or policy.auth_mode != "database"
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
    placeholder = "?" if provider == "sqlserver" else "%s"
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
            predicates.append(f"{column} {_OPERATORS[selected['operator']]} {placeholder}")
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
            statement = f"SELECT {selected_columns} FROM {quoted_table}{where} LIMIT %s"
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
    if action == "insert":
        slots = ",".join(placeholder for _ in names)
        statement = f"INSERT INTO {quoted_table} ({','.join(quoted)}) VALUES ({slots})"
        return DatabasePlan(
            provider, operation_id, statement, tuple(values[name] for name in names), True
        )
    if not filters or not primary_value or not policy.primary_keys.get(table):
        raise ConnectorError("CONNECTOR_PRIMARY_KEY_REQUIRED")
    if policy.primary_keys[table] in values:
        raise ConnectorError("CONNECTOR_PRIMARY_KEY_IMMUTABLE")
    statement = (
        f"UPDATE {quoted_table} SET {','.join(f'{name}={placeholder}' for name in quoted)}{where}"
    )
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
    module = {"postgresql": "psycopg", "mysql": MYSQL_DRIVER, "sqlserver": "mssql_python"}.get(
        provider
    )
    if module is None:
        return False
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError, AttributeError):
        return False


def _child_request(
    operation_id: str, args: dict[str, Any], policy: ConnectorPolicy, credential: str | SecretStr
) -> bytes:
    plan(operation_id, args, policy)
    secret = credential.get_secret_value() if isinstance(credential, SecretStr) else credential
    if not isinstance(secret, str):
        raise ConnectorError("CONNECTOR_CREDENTIAL_INVALID")
    try:
        encoded_secret = secret.encode("utf-8")
        if not 0 < len(encoded_secret) <= 65_536:
            raise ConnectorError("CONNECTOR_CREDENTIAL_INVALID")
        credentials = decode_json(encoded_secret, 65_536, "CONNECTOR_CREDENTIAL_INVALID")
    except (SandboxError, UnicodeError):
        raise ConnectorError("CONNECTOR_CREDENTIAL_INVALID") from None
    if (
        not isinstance(credentials, dict)
        or not {"username", "password"} <= set(credentials)
        or set(credentials) - {"username", "password", "ca_file", "auth_plugin"}
    ):
        raise ConnectorError("CONNECTOR_CREDENTIAL_INVALID")
    for key, value in credentials.items():
        if (
            not isinstance(value, str)
            or not value
            or len(value) > (65_536 if key == "password" else 4096)
            or any(ord(char) < 32 or ord(char) == 127 for char in value)
        ):
            raise ConnectorError("CONNECTOR_CREDENTIAL_INVALID")
    if credentials.get("auth_plugin", "caching_sha2_password") not in {
        "caching_sha2_password",
        "mysql_native_password",
    }:
        raise ConnectorError("CONNECTOR_CREDENTIAL_INVALID")
    # One exact operation/resource reaches this child, never the broker's other accounts/grants.
    table = args["table"]
    narrowed = policy.model_copy(
        update={
            "allowed_operations": (operation_id,),
            "allowed_resource_ids": {"tables": (table,)},
            "allowed_fields": {table: policy.allowed_fields.get(table, ())},
            "primary_keys": {table: policy.primary_keys[table]}
            if table in policy.primary_keys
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
        dispatched_write = not str(request.get("operation_id", "")).endswith(".select")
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


def execute(
    operation_id: str,
    args: dict[str, Any],
    policy: ConnectorPolicy,
    credential: str | SecretStr,
    *,
    cancelled: Callable[[], bool] | None = None,
) -> AdapterResult:
    selected = plan(operation_id, args, policy)
    if not driver_available(policy.provider):
        raise ConnectorError("CONNECTOR_DRIVER_UNAVAILABLE")
    payload = _child_request(operation_id, args, policy, credential)
    result = run_child(payload, timeout_seconds=policy.timeout_seconds, cancelled=cancelled)
    if selected.write:
        if (
            not isinstance(result, dict)
            or set(result) != {"affected_rows"}
            or type(result["affected_rows"]) is not int
            or not 0 <= result["affected_rows"] <= 1
        ):
            raise ConnectorError("CONNECTOR_OUTPUT_INVALID", outcome_unknown=True)
    elif not isinstance(result, dict) or set(result) != {
        "columns",
        "rows",
        "row_count",
        "truncated",
    }:
        raise ConnectorError("CONNECTOR_OUTPUT_INVALID")
    return AdapterResult(sanitize_response(result))
