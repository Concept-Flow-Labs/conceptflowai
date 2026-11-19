"""Operator admission must fail before SQL or storage when review evidence is incomplete."""

import importlib.util
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from conceptflowai.operations.erasure_journal import ErasureEvent, JournalReceipt, JournalWatermark
from conceptflowai.operations.models import WorkspacePurgeClaim
from conceptflowai.operations.purge import (
    PurgeError,
    PurgeRepository,
    _journal,
    verify_purge_operator_role,
)


def receipt() -> JournalReceipt:
    event = ErasureEvent(uuid4(), uuid4(), uuid4(), datetime(2026, 11, 19, tzinfo=UTC))
    return JournalReceipt(event, JournalWatermark(2, "a" * 64), "a" * 64, "synthetic-operator")


def test_journal_projection_contains_only_immutable_scope_and_verified_watermark_metadata() -> None:
    entry = receipt()
    value = json.loads(_journal(entry, JournalWatermark(3, "b" * 64)))
    assert value == {
        "id": str(entry.event.deletion_job_id),
        "workspace_id": str(entry.event.workspace_id),
        "generation": str(entry.event.generation),
        "requested_at": entry.event.requested_at.isoformat(),
        "entry_hash": "a" * 64,
        "entry_sequence": 2,
        "key_id": "synthetic-operator",
        "watermark_sequence": 3,
        "watermark_hash": "b" * 64,
    }


@pytest.mark.parametrize("latest", [JournalWatermark(1, "c" * 64), JournalWatermark(2, "b" * 64)])
def test_independent_watermark_cannot_be_older_or_differ_at_the_same_sequence(
    latest: JournalWatermark,
) -> None:
    with pytest.raises(PurgeError, match="PURGE_JOURNAL_INVALID"):
        _journal(receipt(), latest)


@pytest.mark.parametrize(
    "change",
    [
        {"entry_hash": "d" * 64},
        {"key_id": "unbounded private\nlabel"},
        {"watermark": JournalWatermark()},
    ],
)
def test_malformed_receipt_is_rejected(change: dict[str, object]) -> None:
    with pytest.raises(PurgeError, match="PURGE_JOURNAL_INVALID"):
        _journal(replace(receipt(), **change), JournalWatermark(3, "b" * 64))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "writers,providers,seconds",
    [
        (False, True, 60),
        (True, False, 60),
        (1, True, 60),
        (True, True, 29),
        (True, True, 121),
        (True, True, True),
    ],
)
def test_claim_requires_both_drain_attestations_and_bounded_lease_before_sql(
    writers: bool,
    providers: bool,
    seconds: int,
) -> None:
    repository = PurgeRepository(Mock())
    sql = Mock()
    repository._call = sql  # type: ignore[method-assign]
    entry = receipt()
    with pytest.raises(PurgeError, match="PURGE_INPUT_INVALID"):
        repository.claim(
            entry.event.deletion_job_id,
            entry.event.generation,
            1,
            "c" * 64,
            entry,
            entry.watermark,
            storage_writers_drained=writers,
            provider_calls_drained=providers,
            lease_seconds=seconds,
        )
    sql.assert_not_called()


def test_privileged_or_table_capable_operator_connection_is_refused() -> None:
    engine = Mock()
    engine.connect.return_value.__enter__ = Mock(return_value=Mock(scalar=Mock(return_value=False)))
    engine.connect.return_value.__exit__ = Mock(return_value=False)
    with pytest.raises(PurgeError, match="PURGE_PRINCIPAL_INVALID"):
        verify_purge_operator_role(engine)


def _migration(action: str) -> list[str]:
    path = Path(__file__).parents[2] / "migrations/versions/0014_workspace_purge.py"
    spec = importlib.util.spec_from_file_location("purge_migration", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    statements: list[str] = []
    module.__dict__["op"] = SimpleNamespace(
        execute=lambda value: statements.append(str(value)),
        drop_table=lambda name: statements.append("DROP TABLE " + name),
    )
    getattr(module, action)()
    return statements


def test_purge_scope_has_no_fk_into_a_potentially_older_restored_backup() -> None:
    assert not WorkspacePurgeClaim.__table__.foreign_keys


def test_purge_sql_is_execute_only_scoped_and_preserves_lock_order() -> None:
    statements = _migration("upgrade")
    sql = "\n".join(statements)
    assert "CREATE ROLE" not in sql and "PASSWORD" not in sql
    grants = [
        value
        for value in statements
        if value.startswith("GRANT") and "conceptflowai_purge_operator" in value
    ]
    assert all("EXECUTE ON FUNCTION" in value or "USAGE ON SCHEMA" in value for value in grants)
    lock = next(value for value in statements if "CREATE FUNCTION operations_purge_lock(" in value)
    assert lock.index("connection-identity-authority-v1") < lock.index("scope::text")
    assert "DISABLE TRIGGER" not in sql and "session_replication_role" not in sql
    assert "__COUNTS__" not in sql and "__DELETES__" not in sql and "__REMAINS__" not in sql
    assert all(value.count("$$") % 2 == 0 for value in statements)
    assert "source_import_files" in sql and "notification_reads" in sql
    assert "storage_writers_drained_at" in sql and "provider_calls_drained_at" in sql


def test_downgrade_refuses_to_erase_existing_journal_scopes() -> None:
    statements = _migration("downgrade")
    refusal = next(
        index for index, value in enumerate(statements) if "Cannot downgrade retained" in value
    )
    deletion = next(index for index, value in enumerate(statements) if "DROP TABLE" in value)
    assert refusal < deletion
    assert not any("DELETE FROM" in value for value in statements)
