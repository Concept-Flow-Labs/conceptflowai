"""References cannot create dependencies on another tenant's retained receipts."""

from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from sqlalchemy import insert, literal, null, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.sql import ColumnElement
from sqlalchemy.sql.schema import Table

from conceptflowai.connections.models import SourceConnection, SourceImportJob
from conceptflowai.db import transaction
from tests.integration.conftest import IdentityDatabase
from tests.integration.test_connection_repository import pytestmark as pytestmark
from tests.integration.test_connection_repository import (
    queue,
    setup_source,
)
from tests.integration.test_connection_repository import source_database as source_database


def _copy(table: Table, template: UUID, overrides: dict[str, Any]) -> Any:
    expressions: list[ColumnElement[Any]] = []
    for column in table.columns:
        if column.name not in overrides:
            expressions.append(column)
        elif overrides[column.name] is None:
            expressions.append(null())
        else:
            expressions.append(literal(overrides[column.name], type_=column.type))
    return insert(table).from_select(
        [column.name for column in table.columns],
        select(*expressions).where(table.c.id == template),
        include_defaults=False,
    )


def test_cross_workspace_replacement_is_rejected_by_rls_and_composite_fk(
    source_database: IdentityDatabase,
) -> None:
    owned, foreign = setup_source(source_database), setup_source(source_database)
    foreign.repository.pause(foreign.owner, foreign.connection.id, foreign.connection.state_version)
    overrides = {
        "id": uuid4(),
        "idempotency_key": uuid4().hex,
        "state": "DRAFT",
        "state_version": 1,
        "revocation_generation": 1,
        "authorized_at": None,
        "cursor": None,
        "replaces_connection_id": foreign.connection.id,
    }
    for is_app, expected in ((True, "42501"), (False, "23503")):
        with pytest.raises(DBAPIError) as rejected:
            if is_app:
                with transaction(
                    source_database.runtime_engine, owned.owner, owned.workspace
                ) as session:
                    session.execute(
                        _copy(
                            cast(Table, SourceConnection.__table__), owned.connection.id, overrides
                        )
                    )
            else:
                with source_database.admin_engine.begin() as connection:
                    connection.execute(
                        _copy(
                            cast(Table, SourceConnection.__table__), owned.connection.id, overrides
                        )
                    )
        assert getattr(rejected.value.orig, "sqlstate", None) == expected


def test_cross_workspace_retry_is_rejected_by_rls_and_composite_fk(
    source_database: IdentityDatabase,
) -> None:
    owned, foreign = setup_source(source_database), setup_source(source_database)
    own_id, foreign_id = queue(owned), queue(foreign)
    own_job = owned.repository.get_job(owned.owner, own_id)
    foreign_job = foreign.repository.get_job(foreign.owner, foreign_id)
    owned.repository.cancel_import(owned.owner, own_job.id, own_job.state_version)
    foreign.repository.cancel_import(foreign.owner, foreign_job.id, foreign_job.state_version)
    for is_app, expected in ((True, "42501"), (False, "23503")):
        overrides = {
            "id": uuid4(),
            "idempotency_key": uuid4().hex,
            "retry_of_job_id": foreign_job.id,
            "state": "QUEUED" if is_app else "CANCELLED",
            "capacity_held": is_app,
            "finished_at": None,
        }
        with pytest.raises(DBAPIError) as rejected:
            if is_app:
                with transaction(
                    source_database.runtime_engine, owned.owner, owned.workspace
                ) as session:
                    session.execute(
                        _copy(cast(Table, SourceImportJob.__table__), own_job.id, overrides)
                    )
            else:
                with source_database.admin_engine.begin() as connection:
                    connection.execute(
                        _copy(cast(Table, SourceImportJob.__table__), own_job.id, overrides)
                    )
        assert getattr(rejected.value.orig, "sqlstate", None) == expected
