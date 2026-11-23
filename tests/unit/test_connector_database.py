"""Structured database contracts and trusted child lifecycle; no external database account."""

import json
import socket
import sqlite3
import ssl
import subprocess
import sys
from contextlib import closing
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest

from conceptflowai.connectors import mongodb, redis
from conceptflowai.connectors.configuration import SQL_PROVIDERS, ConnectorPolicy
from conceptflowai.connectors.contracts import ConnectorError
from conceptflowai.connectors.database import (
    DRIVERS,
    MAX_MEMORY_BYTES,
    OPERATION_DESCRIPTORS,
    _child_request,
    driver_available,
    execute,
    normalize_cell,
    plan,
    result_rows,
    run_child,
)
from conceptflowai.connectors.db_child import (
    _connect,
    _endpoint,
    _pinned_dns,
    perform_operation,
)


def policy(provider: str = "postgresql", **changes: Any) -> ConnectorPolicy:
    values = {
        "id": "database",
        "label": "Approved source",
        "provider": provider,
        "workspace_id": uuid4(),
        "owner_user_id": uuid4(),
        "base_url": f"{provider}://db.example.invalid",
        "allowed_operations": (f"{provider}.select", f"{provider}.insert", f"{provider}.update"),
        "allowed_resource_ids": {"tables": ("contacts",)},
        "allowed_fields": {"contacts": ("id", "name", "amount")},
        "primary_keys": {"contacts": "id"},
        "database_name": "fixture",
        "database_host": "db.example.invalid",
        "auth_mode": "database",
        "token_kind": "service",
        "credential_ref": "FIXTURE_DATABASE_PASSWORD",
    }
    return ConnectorPolicy.model_validate(values | changes)


def arguments(**changes: Any) -> dict[str, Any]:
    return {"table": "contacts", "columns": ["id", "name"], **changes}


def equality(value: Any = 7, column: str = "id") -> dict[str, str]:
    return {"column": column, "operator": "eq", "value_json": json.dumps(value)}


@pytest.mark.parametrize(
    "provider,quote,slot",
    [
        ("postgresql", '"', "%s"),
        ("cockroachdb", '"', "%s"),
        ("mysql", "`", "%s"),
        ("mariadb", "`", "%s"),
        ("sqlserver", "[", "?"),
        ("oracle", '"', ":filter0"),
    ],
)
def test_structured_selection_quotes_only_identifiers_and_binds_all_values(
    provider: str, quote: str, slot: str
) -> None:
    value = "private-marker'; DROP TABLE contacts; --"
    selected = plan(
        provider + ".select",
        arguments(filters=[equality(value, "name")], limit=3),
        policy(provider),
    )
    assert quote + "contacts" in selected.statement and slot in selected.statement
    assert value not in selected.statement and value in selected.parameters
    assert 4 in selected.parameters and selected.row_limit == 3 and not selected.write
    assert "private-marker" not in repr(selected)


def test_sqlite_reads_only_allowed_columns_from_a_real_snapshot(tmp_path: Path) -> None:
    path = tmp_path / "snapshot?data.sqlite"
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript(
            "CREATE TABLE contacts (id INTEGER PRIMARY KEY, name TEXT, private TEXT);"
            "INSERT INTO contacts VALUES (1, 'visible', 'private-marker');"
            "INSERT INTO contacts VALUES (2, 'next', 'private-marker');"
            "CREATE VIEW contact_view AS SELECT id, name FROM contacts;"
        )
    configured = policy(
        "sqlite",
        auth_mode="none",
        token_kind="none",
        credential_ref=None,
        database_name=str(path),
        allowed_operations=("sqlite.select",),
        allowed_resource_ids={"tables": ("contacts", "contact_view")},
        allowed_fields={"contacts": ("id", "name"), "contact_view": ("id", "name")},
    )
    before = path.read_bytes()
    assert execute("sqlite.select", arguments(limit=1), configured, "").value == {
        "columns": ["id", "name"],
        "rows": [{"id": 1, "name": "visible"}],
        "row_count": 1,
        "truncated": True,
    }
    with pytest.raises(ConnectorError) as failure:
        execute("sqlite.select", arguments(table="contact_view"), configured, "")
    assert failure.value.code == "CONNECTOR_RESOURCE_FORBIDDEN"
    with pytest.raises(ConnectorError):
        execute("sqlite.select", arguments(columns=["private"]), configured, "")
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


def test_mongodb_projects_allowed_fields_and_bounds_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configured = policy(
        "mongodb",
        allowed_operations=("mongodb.find",),
        allowed_resource_ids={"collections": ("contacts",)},
    )
    args = {
        "collection": "contacts",
        "fields": ["name"],
        "filters": [{"field": "name", "operator": "eq", "value_json": '"Ada"'}],
        "limit": 1,
    }
    selected = mongodb.plan("mongodb.find", args, configured)
    collection = Mock()
    cursor = collection.find.return_value = Mock()
    cursor.__enter__ = Mock(return_value=iter([{"name": "Ada", "secret": "marker"}, {"name": "B"}]))
    cursor.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(
        mongodb,
        "importlib",
        SimpleNamespace(
            import_module=lambda _: SimpleNamespace(ObjectId=UUID, Decimal128=Decimal, Int64=int)
        ),
    )
    assert mongodb.run("find", selected, collection, timeout_ms=200) == {
        "documents": [{"name": "Ada"}],
        "document_count": 1,
        "truncated": True,
    }
    collection.find.assert_called_once_with(
        {"$and": [{"name": {"$eq": "Ada"}}]}, {"name": 1, "_id": 0}, limit=2, max_time_ms=200
    )
    for change in (
        {"fields": ["name.secret"]},
        {"fields": ["password"]},
        {"filters": [{"field": "name", "operator": "eq", "value_json": '{"$ne":null}'}]},
        {"collection": "private"},
    ):
        with pytest.raises(ConnectorError):
            mongodb.plan("mongodb.find", args | change, configured)


def test_mongodb_updates_one_exact_id_and_keeps_it_immutable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configured = policy(
        "mongodb",
        allowed_operations=("mongodb.update", "mongodb.insert"),
        allowed_resource_ids={"collections": ("contacts",)},
        allowed_fields={"contacts": ("_id", "name")},
    )
    args = {
        "collection": "contacts",
        "id_json": '"507f1f77bcf86cd799439011"',
        "object_id": True,
        "values_json": '{"name":"updated"}',
    }
    selected = mongodb.plan("mongodb.update", args, configured)
    marker = object()
    object_id = Mock(return_value=marker)
    monkeypatch.setattr(
        mongodb,
        "importlib",
        SimpleNamespace(import_module=lambda _: SimpleNamespace(ObjectId=object_id)),
    )
    collection = Mock()
    collection.update_one.return_value.modified_count = 1
    assert mongodb.run("update", selected, collection, timeout_ms=50) == {"affected_rows": 1}
    object_id.assert_called_once_with("507f1f77bcf86cd799439011")
    collection.update_one.assert_called_once_with(
        {"_id": {"$eq": marker}}, {"$set": {"name": "updated"}}
    )
    inserted = mongodb.plan(
        "mongodb.insert",
        {
            "collection": "contacts",
            "values_json": '{"name":"new"}',
        },
        configured,
    )
    collection.insert_one.return_value.acknowledged = True
    assert mongodb.run("insert", inserted, collection, timeout_ms=50) == {"affected_rows": 1}
    collection.insert_one.assert_called_once_with({"name": "new"})
    for change in ({"values_json": '{"_id":1}'}, {"id_json": '"not-an-object-id"'}):
        with pytest.raises(ConnectorError):
            mongodb.plan("mongodb.update", args | change, configured)


def test_redis_reads_and_sets_exact_bounded_string_keys() -> None:
    configured = policy(
        "redis",
        allowed_operations=("redis.get", "redis.set"),
        allowed_resource_ids={"keys": ("approved:key",)},
    )
    args = {"key": "approved:key", "value": "ready", "ttl_seconds": 30}
    redis.plan("redis.set", args, configured)
    redis.plan("redis.get", {"key": args["key"]}, configured)
    client = Mock()
    client.set.return_value = True
    assert redis.run("set", args, client) == {"affected_rows": 1}
    client.set.assert_called_once_with("approved:key", "ready", ex=30)
    client.get.side_effect = [b"ready", None, b"\xff", b"a" * 65_537]
    assert redis.run("get", args, client) == {"found": True, "value": "ready"}
    assert redis.run("get", args, client) == {"found": False}
    for _ in range(2):
        with pytest.raises(ConnectorError):
            redis.run("get", args, client)
    for change in ({"key": "other"}, {"value": "é" * 65_536}, {"ttl_seconds": True}):
        with pytest.raises(ConnectorError):
            redis.plan("redis.set", args | change, configured)


@pytest.mark.parametrize(
    "provider", ["postgresql", "mysql", "sqlserver", "mariadb", "cockroachdb", "oracle"]
)
def test_insert_and_primary_key_update_are_bound_single_row_intents(provider: str) -> None:
    configured = policy(provider)
    inserted = plan(
        provider + ".insert",
        {"table": "contacts", "values_json": '{"id":7,"name":"private-marker"}'},
        configured,
    )
    assert inserted.write and inserted.statement.startswith("INSERT INTO")
    assert inserted.parameters == (7, "private-marker") and "private-marker" not in repr(inserted)
    updated = plan(
        provider + ".update",
        {"table": "contacts", "values_json": '{"name":"private-marker"}', "filters": [equality()]},
        configured,
    )
    assert updated.write and updated.parameters == ("private-marker", 7)
    assert updated.statement.startswith("UPDATE ")


@pytest.mark.parametrize(
    "args",
    [
        arguments(table="not-approved"),
        arguments(columns=["password"]),
        arguments(columns=["id;DROP"]),
        arguments(columns=["id", "id"]),
        arguments(columns=[["id"]]),
        arguments(columns=[]),
        arguments(filters=[equality(1, "password")]),
        arguments(limit=True),
        arguments(limit=1001),
        arguments(sql="SELECT * FROM private"),
        arguments(filters=[{"column": "id", "operator": [], "value_json": "1"}]),
        arguments(filters=[{"column": "id", "operator": "eq", "value_json": '{"secret":1}'}]),
        arguments(filters=[{"column": "id", "operator": "eq", "value_json": "NaN"}]),
    ],
)
def test_selection_rejects_implicit_resources_fields_sql_and_malformed_values(
    args: dict[str, Any],
) -> None:
    with pytest.raises(ConnectorError):
        plan("postgresql.select", args, policy())


@pytest.mark.parametrize(
    "changes",
    [
        {"filters": []},
        {"filters": [equality(1, "name")]},
        {"filters": [{"column": "id", "operator": "gt", "value_json": "7"}]},
        {"filters": [equality(None)]},
        {"values_json": '{"id":9}'},
        {"values_json": "{}"},
        {"values_json": '{"name":{"nested":1}}'},
        {"values_json": '{"name":1,"name":2}'},
    ],
)
def test_updates_require_exact_key_and_do_not_allow_key_changes(changes: dict[str, Any]) -> None:
    args = {
        "table": "contacts",
        "values_json": '{"name":"changed"}',
        "filters": [equality()],
    } | changes
    with pytest.raises(ConnectorError):
        plan("postgresql.update", args, policy())


def test_null_filter_uses_sql_null_semantics_without_coercion() -> None:
    selected = plan("postgresql.select", arguments(filters=[equality(None, "name")]), policy())
    assert '"name" IS NULL' in selected.statement and selected.parameters == (101,)


@pytest.mark.parametrize(
    "value,expected",
    [
        (Decimal("1234567890.00100"), "1234567890.00100"),
        (9007199254740992, "9007199254740992"),
        (datetime(2026, 1, 1, tzinfo=UTC), "2026-01-01T00:00:00+00:00"),
        (date(2026, 1, 1), "2026-01-01"),
        (UUID(int=1), "00000000-0000-0000-0000-000000000001"),
        (b"abc", "YWJj"),
        (False, False),
        (None, None),
        (7, 7),
        (1.25, 1.25),
    ],
)
def test_result_codec_preserves_exact_and_non_json_native_values(value: Any, expected: Any) -> None:
    assert normalize_cell(value) == expected


@pytest.mark.parametrize("value", [Decimal("NaN"), float("inf"), object(), b"x" * 98_305])
def test_result_codec_rejects_unknown_or_unbounded_values(value: Any) -> None:
    with pytest.raises(ConnectorError):
        normalize_cell(value)


def test_row_limit_is_explicit_and_column_identity_is_verified() -> None:
    selected = plan("postgresql.select", arguments(limit=1), policy())
    assert result_rows(selected, [(7, "one"), (8, "two")], ["id", "name"]) == {
        "columns": ["id", "name"],
        "rows": [{"id": 7, "name": "one"}],
        "row_count": 1,
        "truncated": True,
    }
    with pytest.raises(ConnectorError):
        result_rows(selected, [(7, "private-marker")], ["id", "other"])
    with pytest.raises(ConnectorError):
        result_rows(selected, [(7,)], ["id", "name"])
    with pytest.raises(ConnectorError):
        result_rows(selected, [(7, "private-marker\x00")], ["id", "name"])


class Cursor:
    def __init__(
        self, rows: list[Any] | None = None, *, affected: int = 1, failure: bool = False
    ) -> None:
        self.rows, self.rowcount, self.failure = rows or [], affected, failure
        self.description = [("id",), ("name",)]
        self.calls: list[Any] = []
        self.closed = False

    def execute(self, statement: str, parameters: Any = ()) -> None:
        self.calls.append((statement, parameters))
        if self.failure:
            raise RuntimeError("private-marker")

    def fetchmany(self, count: int) -> list[Any]:
        return self.rows[:count]

    def close(self) -> None:
        self.closed = True


class Connection:
    def __init__(self, cursor: Cursor, *, commit_failure: bool = False) -> None:
        self.selected, self.commit_failure = cursor, commit_failure
        self.commits = self.rollbacks = 0
        self.closed = False

    def cursor(self) -> Cursor:
        return self.selected

    def commit(self) -> None:
        self.commits += 1
        if self.commit_failure:
            raise OSError("private-marker")

    def rollback(self) -> None:
        self.rollbacks += 1

    def close(self) -> None:
        self.closed = True


def resolver(host: str, port: int, **options: Any) -> list[Any]:
    return [(None, None, None, None, ("1.1.1.1", port))]


def request(
    operation: str = "postgresql.select", args: dict[str, Any] | None = None
) -> dict[str, Any]:
    configured = policy(operation.partition(".")[0])
    return cast(
        dict[str, Any],
        json.loads(
            _child_request(
                operation,
                args or arguments(),
                configured,
                '{"username":"fixture","password":"private-marker"}',
            )
        ),
    )


@pytest.mark.parametrize("provider", ["postgresql", "mysql", "sqlserver"])
def test_trusted_child_read_enforces_requested_shape_rolls_back_and_closes(provider: str) -> None:
    cursor = Cursor([(7, "one")])
    connection = Connection(cursor)
    connector = Mock(return_value=connection)
    result = perform_operation(request(provider + ".select"), connect=connector, resolver=resolver)
    assert result["ok"] and result["value"]["rows"] == [{"id": 7, "name": "one"}]
    assert (
        connection.commits == 0
        and connection.rollbacks >= 1
        and connection.closed
        and cursor.closed
    )
    assert connector.call_args.args[2] == "1.1.1.1"
    if provider == "postgresql":
        assert cursor.calls[0] == ("SET TRANSACTION READ ONLY", ())
    if provider == "mysql":
        assert cursor.calls[0] == ("START TRANSACTION READ ONLY", ())


@pytest.mark.parametrize("affected,accepted", [(0, True), (1, True), (2, False), (-1, False)])
def test_child_commits_only_known_single_row_mutations(affected: int, accepted: bool) -> None:
    cursor = Cursor(affected=affected)
    connection = Connection(cursor)
    result = perform_operation(
        request("postgresql.insert", {"table": "contacts", "values_json": '{"id":7}'}),
        connect=lambda *args: connection,
        resolver=resolver,
    )
    assert result["ok"] == accepted
    assert connection.commits == int(accepted) and connection.closed and cursor.closed
    if not accepted:
        assert result["code"] == "CONNECTOR_WRITE_LIMIT" and not result["outcome_unknown"]
        assert connection.rollbacks >= 1


def test_commit_or_dispatched_statement_failure_retains_uncertainty_and_hides_values() -> None:
    for cursor, commit_failure in [(Cursor(), True), (Cursor(failure=True), False)]:
        connection = Connection(cursor, commit_failure=commit_failure)
        result = perform_operation(
            request("postgresql.insert", {"table": "contacts", "values_json": '{"id":7}'}),
            connect=Mock(return_value=connection),
            resolver=resolver,
        )
        assert not result["ok"] and result["outcome_unknown"]
        assert "private-marker" not in str(result) and connection.closed and cursor.closed


def test_connection_failure_is_known_before_dispatch_and_never_contains_credentials() -> None:
    def failure(*args: Any) -> Any:
        raise OSError("private-marker")

    result = perform_operation(request(), connect=failure, resolver=resolver)
    assert (
        not result["ok"] and not result["outcome_unknown"] and "private-marker" not in str(result)
    )


@pytest.mark.parametrize("provider", ["postgresql", "mysql", "sqlserver"])
def test_driver_options_require_tls_original_hostname_and_bound_timeouts(
    monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    module = SimpleNamespace(connect=Mock(return_value=SimpleNamespace()))
    monkeypatch.setitem(DRIVERS, "mysql", "mysql.connector")
    monkeypatch.setattr(
        "conceptflowai.connectors.db_child.importlib.import_module", lambda name: module
    )
    configured = policy(provider)
    _connect(
        configured,
        {"username": "app", "password": "private-marker"},
        "1.1.1.1",
        "db.example.invalid",
        1433 if provider == "sqlserver" else 5432,
        "fixture",
    )
    args, options = module.connect.call_args
    assert options["autocommit"] is False
    if provider == "postgresql":
        assert options["hostaddr"] == "1.1.1.1" and options["host"] == "db.example.invalid"
        assert options["sslmode"] == "verify-full" and options["sslrootcert"] == "system"
        assert options["sslcertmode"] == "disable" and options["connect_timeout"] <= 5
    elif provider == "mysql":
        assert options["host"] == "db.example.invalid" and options["use_pure"] is True
        assert (
            options["ssl_verify_cert"]
            and options["ssl_verify_identity"]
            and not options["ssl_disabled"]
        )
        assert options["read_timeout"] == 30 and options["write_timeout"] == 30
    else:
        assert "Server={tcp:1.1.1.1,1433}" in args[0]
        assert "HostnameInCertificate={db.example.invalid}" in args[0]
        assert "Encrypt={yes}" in args[0] and "TrustServerCertificate={no}" in args[0]
        assert module.connect.return_value.timeout == 30


@pytest.mark.parametrize("auth", [None, "mysql_native_password"])
def test_pymysql_pins_hostname_tls_and_account_authentication(
    monkeypatch: pytest.MonkeyPatch, auth: str | None
) -> None:
    class FakeConnection:
        def __init__(self, **options: Any) -> None:
            self.options = options
            self.address = socket.getaddrinfo(options["host"], options["port"])[0][4][0]
            self._auth_plugin_name = "server-suggestion"

        def _request_authentication(self) -> None:
            self.selected = self._auth_plugin_name

    driver = SimpleNamespace(Connection=FakeConnection)
    monkeypatch.setitem(DRIVERS, "mysql", "pymysql")
    importer = Mock(return_value=driver)
    monkeypatch.setattr("conceptflowai.connectors.db_child.importlib.import_module", importer)
    credential = {"username": "app", "password": "utf8-見"}
    if auth is not None:
        credential["auth_plugin"] = auth
    connection = _connect(policy("mysql"), credential, "1.1.1.1", "db.example.invalid", 3306, "db")
    importer.assert_called_once_with("pymysql")
    assert connection.address == "1.1.1.1" and connection.options["host"] == "db.example.invalid"
    assert connection.options["autocommit"] is False
    assert connection.options["local_infile"] is False
    assert connection.options["password"] == credential["password"].encode("utf-8")
    assert connection.options["connect_timeout"] == 5
    assert connection.options["read_timeout"] == connection.options["write_timeout"] == 30
    assert connection.options["init_command"] == (
        "SET SESSION MAX_EXECUTION_TIME=30000, innodb_lock_wait_timeout=5"
    )
    context = connection.options["ssl"]
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
    assert context.minimum_version == ssl.TLSVersion.TLSv1_2
    assert context.maximum_version == ssl.TLSVersion.TLSv1_3
    connection._request_authentication()
    assert connection.selected == (auth or "caching_sha2_password")
    assert connection._get_auth_plugin_handler(connection.selected.encode()) is None
    with pytest.raises(ConnectorError) as failure:
        connection._get_auth_plugin_handler(b"mysql_clear_password")
    assert failure.value.code == "CONNECTOR_AUTH_PLUGIN_MISMATCH"


def test_mysql_dns_pinning_is_local_restored_and_cannot_resolve_another_destination() -> None:
    before = socket.getaddrinfo
    with _pinned_dns("db.example.invalid", 3306, "1.1.1.1"):
        assert socket.getaddrinfo("db.example.invalid", 3306)[0][4] == ("1.1.1.1", 3306)
        with pytest.raises(OSError):
            socket.getaddrinfo("other.example.invalid", 3306)
    assert socket.getaddrinfo is before


def test_account_endpoint_and_credentials_are_not_workflow_arguments() -> None:
    assert _endpoint(policy()) == ("db.example.invalid", 5432, "fixture")
    for secret in (
        "literal-password",
        "\ud800",
        "{}",
        '{"username":"app","password":"secret","host":"evil"}',
        '{"username":"app","password":"secret","ssl_disabled":"true"}',
    ):
        with pytest.raises(ConnectorError):
            _child_request("postgresql.select", arguments(), policy(), secret)
    with pytest.raises(ConnectorError):
        plan("postgresql.select", arguments(host="evil"), policy())


def test_execution_routes_only_one_scoped_payload_to_child(monkeypatch: pytest.MonkeyPatch) -> None:
    configured = policy()
    monkeypatch.setattr("conceptflowai.connectors.database.driver_available", lambda provider: True)
    invoke = Mock(
        return_value={
            "columns": ["id", "name"],
            "rows": [{"id": 7, "name": "one"}],
            "row_count": 1,
            "truncated": False,
        }
    )
    monkeypatch.setattr("conceptflowai.connectors.database.run_child", invoke)
    result = execute(
        "postgresql.select",
        arguments(),
        configured,
        '{"username":"app","password":"private-marker"}',
    )
    assert result.value["row_count"] == 1
    body = json.loads(invoke.call_args.args[0])
    assert body["policy"]["allowed_operations"] == ["postgresql.select"]
    assert body["policy"]["allowed_resource_ids"] == {"tables": ["contacts"]}
    assert "private-marker" not in repr(result)


def test_missing_optional_driver_fails_without_a_child_or_external_io(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "conceptflowai.connectors.database.driver_available", lambda provider: False
    )
    invoke = Mock()
    monkeypatch.setattr("conceptflowai.connectors.database.run_child", invoke)
    with pytest.raises(ConnectorError) as failure:
        execute("mysql.select", arguments(), policy("mysql"), "unused-secret")
    assert failure.value.code == "CONNECTOR_DRIVER_UNAVAILABLE" and not invoke.called
    assert driver_available("unknown") is False


def fake_child(monkeypatch: pytest.MonkeyPatch, source: str) -> list[subprocess.Popen[bytes]]:
    original = subprocess.Popen
    processes: list[subprocess.Popen[bytes]] = []

    def launch(argv: Any, **options: Any) -> subprocess.Popen[bytes]:
        assert argv[1:4] == ["-I", "-B", "-m"]
        process = original([sys.executable, "-I", "-B", "-c", source], **options)
        processes.append(process)
        return process

    monkeypatch.setattr("conceptflowai.connectors.database.subprocess.Popen", launch)
    return processes


def payload(write: bool = False) -> bytes:
    return _child_request(
        "postgresql.insert" if write else "postgresql.select",
        {"table": "contacts", "values_json": '{"id":7}'} if write else arguments(),
        policy(),
        '{"username":"app","password":"private-marker"}',
    )


def test_real_child_channel_has_no_ambient_secret_or_credentials_in_argv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CFA_DB_PRIVATE_SECRET", "private-marker")
    processes = fake_child(
        monkeypatch,
        "import json,os,sys; json.load(sys.stdin); "
        'print(json.dumps({"ok":True,"value":'
        '{"ambient_secret":os.environ.get("CFA_DB_PRIVATE_SECRET")}}))',
    )
    assert run_child(payload(), timeout_seconds=3) == {"ambient_secret": None}
    assert all(process.poll() is not None for process in processes)
    assert all("private-marker" not in str(process.args) for process in processes)


@pytest.mark.parametrize("write", [False, True])
def test_deadline_kills_and_reaps_trusted_child_without_replaying(
    monkeypatch: pytest.MonkeyPatch, write: bool
) -> None:
    processes = fake_child(monkeypatch, "import sys,time; sys.stdin.buffer.read(); time.sleep(30)")
    with pytest.raises(ConnectorError) as failure:
        run_child(payload(write), timeout_seconds=0.1)
    assert failure.value.code == "CONNECTOR_TIMEOUT" and failure.value.outcome_unknown == write
    assert len(processes) == 1 and processes[0].poll() is not None


def test_cancel_before_child_start_does_not_launch_or_transmit_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launch = Mock()
    monkeypatch.setattr("conceptflowai.connectors.database.subprocess.Popen", launch)
    with pytest.raises(ConnectorError) as failure:
        run_child(payload(True), timeout_seconds=2, cancelled=lambda: True)
    assert failure.value.code == "CONNECTOR_CANCELLED" and not failure.value.outcome_unknown
    launch.assert_not_called()


def test_output_flood_and_memory_limit_kill_child(monkeypatch: pytest.MonkeyPatch) -> None:
    processes = fake_child(monkeypatch, 'import sys; sys.stdin.buffer.read(); print("x"*500000)')
    with pytest.raises(ConnectorError) as failure:
        run_child(payload(), timeout_seconds=3)
    assert failure.value.code == "CONNECTOR_OUTPUT_LIMIT" and processes[0].poll() is not None
    monkeypatch.undo()
    processes = fake_child(monkeypatch, "import sys,time; sys.stdin.buffer.read(); time.sleep(30)")
    monkeypatch.setattr(
        "conceptflowai.connectors.database.psutil.Process",
        lambda pid: SimpleNamespace(memory_info=lambda: SimpleNamespace(rss=MAX_MEMORY_BYTES + 1)),
    )
    with pytest.raises(ConnectorError) as failure:
        run_child(payload(True), timeout_seconds=3)
    assert failure.value.code == "CONNECTOR_MEMORY_LIMIT" and failure.value.outcome_unknown
    assert processes[0].poll() is not None


def test_actual_fixed_child_rejects_invalid_request_without_database_io() -> None:
    with pytest.raises(ConnectorError) as failure:
        run_child(b"{}", timeout_seconds=5)
    assert failure.value.code == "CONNECTOR_CHILD_FAILED"
    assert "private-marker" not in str(failure.value)


def test_all_nine_database_operations_publish_explicit_capability_notes() -> None:
    assert len(OPERATION_DESCRIPTORS) == 19
    assert {op["provider"] for op in OPERATION_DESCRIPTORS} == SQL_PROVIDERS
    assert {op["operation_id"].split(".")[1] for op in OPERATION_DESCRIPTORS} == {
        "select",
        "insert",
        "update",
    }
    assert all("No arbitrary SQL" in op["description"] for op in OPERATION_DESCRIPTORS)
