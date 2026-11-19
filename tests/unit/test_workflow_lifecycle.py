"""Lifecycle tokens and narrow metadata authority checks without service IO."""

from typing import Any, cast
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from conceptflowai.workflows.lifecycle import (
    WorkflowArchivedError,
    lifecycle_etag,
    require_active_workflow,
)


@pytest.mark.parametrize("version", [1, 2, 100, 2_147_483_647])
def test_lifecycle_etag_uses_its_own_strong_numeric_version(version: int) -> None:
    assert lifecycle_etag(version) == f'"{version}"'


@pytest.mark.parametrize("version", [None, True, False, 0, -1, 2_147_483_648, 1.0, "1", [], {}])
def test_lifecycle_etag_rejects_invalid_or_ambiguous_versions(version: Any) -> None:
    with pytest.raises(ValueError):
        lifecycle_etag(version)


@pytest.mark.parametrize("admitted", [False, None, 0, 1, "true"])
def test_lifecycle_projection_must_return_explicit_true(admitted: Any) -> None:
    session = Mock(spec=Session)
    session.scalar.return_value = admitted
    with pytest.raises(WorkflowArchivedError) as error:
        require_active_workflow(cast(Session, session), uuid4(), uuid4())
    assert error.value.code == "WORKFLOW_ARCHIVED"
    session.execute.assert_not_called()


def test_lifecycle_projection_uses_bound_identifiers_and_fixed_namespace() -> None:
    session = Mock(spec=Session)
    session.scalar.return_value = True
    workflow, workspace = uuid4(), uuid4()
    require_active_workflow(cast(Session, session), workflow, workspace)
    statement, parameters = session.scalar.call_args.args
    assert str(statement) == "SELECT public.workflow_active(:workflow,:workspace)"
    assert parameters == {"workflow": workflow, "workspace": workspace}


def test_explicit_workspace_guard_precedes_the_projection() -> None:
    session = Mock(spec=Session)
    session.scalar.return_value = True
    workflow, workspace = uuid4(), uuid4()
    require_active_workflow(cast(Session, session), workflow, workspace, lock=True)
    assert [call[0] for call in session.method_calls] == ["execute", "scalar"]
    statement, parameters = session.execute.call_args.args
    assert "pg_advisory_xact_lock_shared" in str(statement)
    assert parameters == {"workspace": str(workspace)}
