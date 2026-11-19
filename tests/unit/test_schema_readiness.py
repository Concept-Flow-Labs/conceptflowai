import asyncio
from unittest.mock import AsyncMock

import psycopg
import pytest

from conceptflowai.api.health import REQUIRED_SCHEMA_REVISION, InfrastructureProbe
from tests.unit.test_scheduling_service import settings


def connection(monkeypatch: pytest.MonkeyPatch, revision: str) -> AsyncMock:
    database, context, cursor = AsyncMock(), AsyncMock(), AsyncMock()
    context.__aenter__.return_value = database
    cursor.fetchone.return_value = (revision,)
    database.execute.return_value = cursor
    monkeypatch.setattr(psycopg.AsyncConnection, "connect", AsyncMock(return_value=context))
    return database


def test_enabled_application_requires_matching_database_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = connection(monkeypatch, REQUIRED_SCHEMA_REVISION)
    asyncio.run(InfrastructureProbe(settings(enabled=True)).database())
    assert [call.args[0] for call in database.execute.call_args_list] == [
        "SELECT 1",
        "SELECT public.conceptflowai_schema_revision()",
    ]


def test_connected_old_schema_is_not_reported_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    connection(monkeypatch, "0009_xlsx_uploads")
    with pytest.raises(ValueError, match="application schema is not ready"):
        asyncio.run(InfrastructureProbe(settings(enabled=True)).database())


def test_previous_schema_without_upload_trigger_fix_is_not_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection(monkeypatch, "0015_source_polling")
    with pytest.raises(ValueError, match="application schema is not ready"):
        asyncio.run(InfrastructureProbe(settings(enabled=True)).database())


def test_unconfigured_foundation_still_probes_only_its_dependencies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = connection(monkeypatch, "unmigrated")
    asyncio.run(InfrastructureProbe(settings()).database())
    database.execute.assert_awaited_once_with("SELECT 1")
