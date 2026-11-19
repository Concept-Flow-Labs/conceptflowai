"""Check assembled SQL without connecting or provisioning any principal."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace


def _statements(action: str) -> list[str]:
    path = Path(__file__).parents[2] / "migrations/versions/0012_connections.py"
    spec = importlib.util.spec_from_file_location("connection_migration", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    statements: list[str] = []
    module.__dict__["op"] = SimpleNamespace(execute=lambda value: statements.append(str(value)))
    getattr(module, action)()
    return statements


def test_connection_upgrade_assembles_restricted_principals_and_all_guards() -> None:
    statements = _statements("upgrade")
    sql = "\n".join(statements)
    assert "Provision the restricted connection principals before migration" in sql
    assert "CREATE ROLE" not in sql and "PASSWORD" not in sql
    assert "connection_capacity_committed" in sql
    assert "connection_file_counters_committed" in sql
    assert "BEFORE UPDATE OF active OR DELETE ON users FOR EACH STATEMENT" in sql
    assert "BEFORE UPDATE OF role OR DELETE ON memberships FOR EACH STATEMENT" in sql
    assert "connection-identity-authority-v1" in sql
    assert all(statement.count("$$") % 2 == 0 for statement in statements)
    assert "{HELPER}" not in sql and "{WORKER}" not in sql
    assert "{counts}" not in sql


def test_connection_projection_qualifies_authority_calls_and_preserves_scan_reason() -> None:
    statements = _statements("upgrade")
    functions = [value for value in statements if value.lstrip().startswith("CREATE FUNCTION")]
    item = next(
        value for value in functions if "FUNCTION connection_item_insert_authorized(" in value
    )
    assert "public.connection_current_job_authorized(j.id)" in item
    assert "FROM public.source_import_files" in item
    artifact = next(value for value in functions if "FUNCTION connection_import_artifact(" in value)
    assert "'error_code',a.error_code" in artifact
    assert "'object_key',a.object_key" in artifact
    assert "'created_at',a.created_at" in artifact


def test_connection_downgrade_preserves_retained_receipt_and_unknown_charge_history() -> None:
    statements = _statements("downgrade")
    refusal = next(i for i, value in enumerate(statements) if "Cannot downgrade retained" in value)
    removal = next(i for i, value in enumerate(statements) if "DROP TABLE" in value)
    assert refusal < removal
    assert not any("DELETE FROM" in value for value in statements)
    assert not any("DROP ROLE" in value for value in statements)


def test_downgrade_removes_receipt_update_policy_before_its_link_table() -> None:
    statements = _statements("downgrade")
    policy = statements.index(
        "DROP POLICY source_import_files_worker_finish ON source_import_files"
    )
    links = statements.index("DROP TABLE source_import_job_files")
    assert policy < links


def test_downgrade_removes_shared_quota_owner_policy_before_source_scope_table() -> None:
    statements = _statements("downgrade")
    policy = statements.index(
        "DROP POLICY connection_request_windows_owner ON connection_request_windows"
    )
    scope = statements.index("DROP TABLE source_connections")
    assert policy < scope
