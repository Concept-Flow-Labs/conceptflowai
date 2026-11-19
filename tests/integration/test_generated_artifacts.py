"""Generated output publication is atomic with a current successful attempt."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, insert, select, text, update
from sqlalchemy.exc import DBAPIError

from conceptflowai.artifacts.generated import PDF_MEDIA_TYPE, TABLE_MEDIA_TYPE, GeneratedArtifacts
from conceptflowai.artifacts.models import Artifact
from conceptflowai.artifacts.repository import ArtifactRecord, ArtifactRepository
from conceptflowai.db import transaction
from conceptflowai.runtime.kernel import KernelError
from conceptflowai.runtime.models import ArtifactReference, RunStep
from conceptflowai.runtime.repository import RuntimeJobs
from tests.integration.test_runtime_repository import Actors, accept
from tests.integration.test_runtime_repository import actors as actors
from tests.integration.test_runtime_repository import runtime_worker_engine as runtime_worker_engine

pytestmark = pytest.mark.integration


def stage(
    service: GeneratedArtifacts, step_id: UUID, token: UUID, *, output_name: str = "table"
) -> ArtifactRecord:
    return service.stage(
        step_id,
        token,
        output_name,
        TABLE_MEDIA_TYPE,
        "parsed.table.json",
        12,
        "1" * 64,
        {"columns": [{"name": "region", "type": "string"}], "rows": [["North"]], "row_count": 1},
    )


def test_stage_is_private_idempotent_and_intent_immutable(
    runtime_engine: Engine, runtime_worker_engine: Engine, actors: Actors
) -> None:
    from conceptflowai.runtime.repository import RunRepository

    accept(RunRepository(runtime_engine), actors)
    jobs = RuntimeJobs(runtime_worker_engine)
    claim = jobs.claim("generated-stage")
    assert claim is not None
    generated = GeneratedArtifacts(runtime_worker_engine)
    first = stage(generated, claim.step.id, claim.lease_token)
    assert first.origin == "GENERATED" and first.state == "STAGING"
    assert first.profile == "table-json-v1"
    assert stage(generated, claim.step.id, claim.lease_token).id == first.id
    assert ArtifactRepository(runtime_engine).get(actors.owner, first.id) is None
    with pytest.raises(KernelError) as caught:
        generated.stage(
            claim.step.id,
            claim.lease_token,
            "table",
            TABLE_MEDIA_TYPE,
            "parsed.table.json",
            13,
            "2" * 64,
            {},
        )
    assert caught.value.code == "GENERATED_OUTPUT_CONFLICT"


def test_bound_version_and_atomic_step_publication_allow_only_next_step(
    runtime_engine: Engine, runtime_worker_engine: Engine, actors: Actors
) -> None:
    from conceptflowai.runtime.repository import RunRepository

    run = accept(RunRepository(runtime_engine), actors)
    jobs = RuntimeJobs(runtime_worker_engine)
    claim = jobs.claim("generated-publish")
    assert claim is not None
    generated = GeneratedArtifacts(runtime_worker_engine)
    artifact = stage(generated, claim.step.id, claim.lease_token)
    version = str(uuid4())
    assert generated.bind_version(artifact.id, claim.step.id, claim.lease_token, version)
    assert generated.bind_version(artifact.id, claim.step.id, claim.lease_token, version)
    with pytest.raises(KernelError):
        generated.bind_version(artifact.id, claim.step.id, claim.lease_token, str(uuid4()))
    assert jobs.mark_started(claim.step.id, claim.lease_token, "a" * 64)
    assert jobs.finish(
        claim.step.id,
        claim.lease_token,
        {"table_artifact": str(artifact.id)},
        generated_artifact_ids=[artifact.id],
    )
    ready = ArtifactRepository(runtime_engine).get(actors.owner, artifact.id)
    assert ready is not None and ready.state == "READY" and ready.object_version_id == version
    assert ready.scan_policy == "generated-table-v1"
    with transaction(runtime_worker_engine) as session:
        assert (
            session.scalar(
                select(ArtifactReference.required_until).where(
                    ArtifactReference.artifact_id == artifact.id
                )
            )
            == run.expires_at
        )
    successor = jobs.claim("generated-consume")
    assert successor is not None
    assert (
        generated.read_authorized(successor.step.id, successor.lease_token, artifact.id).id
        == artifact.id
    )
    with pytest.raises(KernelError):
        generated.read_authorized(successor.step.id, successor.lease_token, uuid4())


def test_unbound_or_unreturned_outputs_cannot_publish(
    runtime_engine: Engine, runtime_worker_engine: Engine, actors: Actors
) -> None:
    from conceptflowai.runtime.repository import RunRepository

    accept(RunRepository(runtime_engine), actors)
    jobs = RuntimeJobs(runtime_worker_engine)
    claim = jobs.claim("generated-incomplete")
    assert claim is not None
    service = GeneratedArtifacts(runtime_worker_engine)
    artifact = stage(service, claim.step.id, claim.lease_token)
    assert jobs.mark_started(claim.step.id, claim.lease_token, "a" * 64)
    assert (
        jobs.finish(
            claim.step.id,
            claim.lease_token,
            {"table_artifact": str(artifact.id)},
            generated_artifact_ids=[artifact.id],
        )
        is False
    )
    service.bind_version(artifact.id, claim.step.id, claim.lease_token, str(uuid4()))
    assert (
        jobs.finish(
            claim.step.id,
            claim.lease_token,
            {"table_artifact": str(uuid4())},
            generated_artifact_ids=[artifact.id],
        )
        is False
    )
    assert (
        jobs.finish(
            claim.step.id,
            claim.lease_token,
            {"table_artifact": str(artifact.id)},
            generated_artifact_ids=[],
        )
        is False
    )
    assert ArtifactRepository(runtime_engine).get(actors.owner, artifact.id) is None


def test_cancelled_or_expired_attempt_never_publishes_staging_bytes(
    runtime_engine: Engine, runtime_worker_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    from conceptflowai.runtime.repository import RunRepository

    repository = RunRepository(runtime_engine)
    accepted = accept(repository, actors)
    jobs = RuntimeJobs(runtime_worker_engine)
    claim = jobs.claim("generated-cancel")
    assert claim is not None
    service = GeneratedArtifacts(runtime_worker_engine)
    artifact = stage(service, claim.step.id, claim.lease_token)
    service.bind_version(artifact.id, claim.step.id, claim.lease_token, str(uuid4()))
    current = repository.get(actors.owner, accepted.id)
    repository.cancel(actors.owner, accepted.id, current.state_version)
    assert (
        jobs.finish(
            claim.step.id,
            claim.lease_token,
            {"table_artifact": str(artifact.id)},
            generated_artifact_ids=[artifact.id],
        )
        is False
    )
    assert ArtifactRepository(runtime_engine).get(actors.owner, artifact.id) is None
    with admin_engine.connect() as connection:
        assert (
            connection.scalar(select(Artifact.state).where(Artifact.id == artifact.id)) == "STAGING"
        )


def test_worker_cannot_publish_generated_output_before_step_success(
    runtime_engine: Engine, runtime_worker_engine: Engine, actors: Actors
) -> None:
    from conceptflowai.runtime.repository import RunRepository

    accept(RunRepository(runtime_engine), actors)
    claim = RuntimeJobs(runtime_worker_engine).claim("generated-guard")
    assert claim is not None
    service = GeneratedArtifacts(runtime_worker_engine)
    artifact = stage(service, claim.step.id, claim.lease_token)
    service.bind_version(artifact.id, claim.step.id, claim.lease_token, str(uuid4()))
    with pytest.raises(DBAPIError) as caught, transaction(runtime_worker_engine) as session:
        session.execute(text("SET LOCAL plan_cache_mode='force_generic_plan'"))
        session.execute(
            update(Artifact)
            .where(Artifact.id == artifact.id)
            .values(
                state="READY",
                verified_sha256="1" * 64,
                verified_size_bytes=12,
                scan_policy="generated-table-v1",
            )
        )
    assert getattr(caught.value.orig, "sqlstate", None) == "23514"
    assert ArtifactRepository(runtime_engine).get(actors.owner, artifact.id) is None


def test_api_cannot_reserve_pdf_or_forge_generated_origin(
    runtime_engine: Engine, actors: Actors
) -> None:
    with pytest.raises(DBAPIError):
        ArtifactRepository(runtime_engine).reserve(
            actors.owner,
            actors.workspace,
            "forged.pdf",
            PDF_MEDIA_TYPE,
            12,
            "1" * 64,
            uuid4().hex,
            "2" * 64,
            900,
            86400,
        )
    with (
        pytest.raises(DBAPIError),
        transaction(runtime_engine, actors.owner, actors.workspace) as session,
    ):
        identity = uuid4()
        session.execute(
            insert(Artifact).values(
                id=identity,
                workspace_id=actors.workspace,
                owner_user_id=actors.owner,
                object_key=f"artifacts/{actors.workspace}/{identity}",
                file_name="forged.pdf",
                media_type=PDF_MEDIA_TYPE,
                origin="GENERATED",
                profile="pdf-report-v1",
                expected_size_bytes=12,
                expected_sha256="1" * 64,
                state="UPLOADING",
                idempotency_key=uuid4().hex,
                request_hash="2" * 64,
                upload_expires_at=datetime.now(UTC) + timedelta(minutes=15),
                expires_at=datetime.now(UTC) + timedelta(days=7),
            )
        )


def test_generated_outputs_do_not_grant_other_workspace_members_access(
    runtime_engine: Engine, runtime_worker_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    from conceptflowai.runtime.repository import RunRepository
    from conceptflowai.tenancy.models import Membership

    accept(RunRepository(runtime_engine), actors)
    jobs = RuntimeJobs(runtime_worker_engine)
    claim = jobs.claim("generated-isolation")
    assert claim is not None
    service = GeneratedArtifacts(runtime_worker_engine)
    artifact = stage(service, claim.step.id, claim.lease_token)
    service.bind_version(artifact.id, claim.step.id, claim.lease_token, str(uuid4()))
    jobs.mark_started(claim.step.id, claim.lease_token, "a" * 64)
    assert jobs.finish(
        claim.step.id,
        claim.lease_token,
        {"table_artifact": str(artifact.id)},
        generated_artifact_ids=[artifact.id],
    )
    with admin_engine.begin() as connection:
        connection.execute(
            insert(Membership).values(
                workspace_id=actors.workspace, user_id=actors.outsider, role="admin"
            )
        )
    assert ArtifactRepository(runtime_engine).get(actors.outsider, artifact.id) is None


def test_generated_metadata_and_private_source_access(
    runtime_engine: Engine, runtime_worker_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    from conceptflowai.runtime.repository import PreparedRun, RunRepository

    source = ArtifactRepository(runtime_engine).reserve(
        actors.owner,
        actors.workspace,
        "source.csv",
        "text/csv",
        12,
        "1" * 64,
        uuid4().hex,
        "2" * 64,
        900,
        86400,
    )
    version = str(uuid4())
    with admin_engine.begin() as connection:
        connection.execute(
            update(Artifact)
            .where(Artifact.id == source.id)
            .values(
                state="READY",
                object_version_id=version,
                verified_sha256="1" * 64,
                verified_size_bytes=12,
                preview={},
                scan_policy="csv-structural-v1",
            )
        )
    RunRepository(runtime_engine).accept(
        actors.owner,
        actors.workflow,
        1,
        uuid4().hex,
        "e" * 64,
        lambda session, revision: PreparedRun(
            {"sales_file": str(source.id)},
            ["parse", "aggregate", "pdf", "download"],
            120,
            3,
            artifact_ids=[source.id],
        ),
    )
    claim = RuntimeJobs(runtime_worker_engine).claim("generated-source")
    assert claim is not None
    service = GeneratedArtifacts(runtime_worker_engine)
    assert (
        service.read_authorized(claim.step.id, claim.lease_token, source.id).object_version_id
        == version
    )
    metadata = service.report_metadata(claim.step.id, claim.lease_token)
    assert metadata["source_file_names"] == ["source.csv"]
    assert metadata["workflow_revision"] == 1 and metadata["data_period"] == "all_rows"
    assert metadata["columns"] == ["region", "revenue_total"]


def test_safe_error_locations_are_persisted_without_source_values(
    runtime_engine: Engine, runtime_worker_engine: Engine, actors: Actors
) -> None:
    from conceptflowai.runtime.repository import RunRepository

    repository = RunRepository(runtime_engine)
    run = accept(repository, actors)
    jobs = RuntimeJobs(runtime_worker_engine)
    claim = jobs.claim("generated-locations")
    assert claim is not None
    with pytest.raises(ValueError):
        jobs.fail(
            claim.step.id,
            claim.lease_token,
            "CSV_DECIMAL_INVALID",
            error_details={"value": "private"},
        )
    assert jobs.fail(
        claim.step.id,
        claim.lease_token,
        "CSV_DECIMAL_INVALID",
        error_details={"row": 3, "column": 2},
    )
    step, attempts = repository.get_step(actors.owner, run.id, claim.step.id)
    assert step.error_details == {"row": 3, "column": 2}
    assert attempts[0].error_details == {"row": 3, "column": 2}
    assert attempts[0].state == "FAILED"


def test_retry_clears_step_error_locations_but_preserves_attempt_history(
    runtime_engine: Engine, runtime_worker_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    from conceptflowai.runtime.repository import RunRepository

    repository = RunRepository(runtime_engine)
    run = accept(repository, actors)
    jobs = RuntimeJobs(runtime_worker_engine)
    first = jobs.claim("generated-retry-location")
    assert first is not None
    assert jobs.fail(
        first.step.id,
        first.lease_token,
        "STORAGE_UNAVAILABLE",
        retryable=True,
        error_details={"row": 2},
    )
    with admin_engine.begin() as connection:
        connection.execute(
            update(RunStep)
            .where(RunStep.id == first.step.id)
            .values(available_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    assert jobs.reconcile() >= 1
    second = jobs.claim("generated-retry-location")
    assert second is not None and second.step.error_details is None
    _, attempts = repository.get_step(actors.owner, run.id, first.step.id)
    assert attempts[0].error_details == {"row": 2}
    assert attempts[1].error_details is None


def test_concurrent_generated_budget_reservations_serialize_and_replay_is_free(
    runtime_engine: Engine, runtime_worker_engine: Engine, actors: Actors
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    from conceptflowai.runtime.repository import RunRepository

    accept(RunRepository(runtime_engine), actors)
    claim = RuntimeJobs(runtime_worker_engine).claim("generated-budget")
    assert claim is not None
    service = GeneratedArtifacts(runtime_worker_engine, max_run_bytes=20)

    def reserve(name: str) -> ArtifactRecord | str:
        try:
            return stage(service, claim.step.id, claim.lease_token, output_name=name)
        except KernelError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(reserve, ("first", "second")))
    successes = [result for result in results if isinstance(result, ArtifactRecord)]
    assert len(successes) == 1 and "ARTIFACT_BUDGET_EXCEEDED" in results
    successful = successes[0]
    assert successful.generated_output_name is not None
    assert (
        stage(
            service, claim.step.id, claim.lease_token, output_name=successful.generated_output_name
        ).id
        == successful.id
    )


def test_input_budget_is_checked_before_acceptance_commits(
    runtime_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    from conceptflowai.runtime.repository import (
        PreparedRun,
        RunRepository,
        RuntimeArtifactBudgetError,
    )

    source = ArtifactRepository(runtime_engine).reserve(
        actors.owner,
        actors.workspace,
        "source.csv",
        "text/csv",
        12,
        "1" * 64,
        uuid4().hex,
        "2" * 64,
        900,
        86400,
    )
    with admin_engine.begin() as connection:
        connection.execute(
            update(Artifact)
            .where(Artifact.id == source.id)
            .values(
                state="READY",
                object_version_id=str(uuid4()),
                verified_sha256="1" * 64,
                verified_size_bytes=12,
                preview={},
                scan_policy="csv-structural-v1",
            )
        )
    repository = RunRepository(runtime_engine)
    with pytest.raises(RuntimeArtifactBudgetError):
        repository.accept(
            actors.owner,
            actors.workflow,
            1,
            uuid4().hex,
            "e" * 64,
            lambda session, revision: PreparedRun(
                {"sales_file": str(source.id)},
                ["parse", "aggregate", "pdf", "download"],
                120,
                3,
                artifact_ids=[source.id],
                max_artifact_bytes=10,
            ),
        )
    assert repository.list_own(actors.owner, actors.workflow) == []


def test_stale_attempt_cannot_bind_or_publish_generated_output(
    runtime_engine: Engine, runtime_worker_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    from conceptflowai.runtime.repository import RunRepository

    accept(RunRepository(runtime_engine), actors)
    jobs = RuntimeJobs(runtime_worker_engine)
    old = jobs.claim("generated-stale")
    assert old is not None
    service = GeneratedArtifacts(runtime_worker_engine)
    artifact = stage(service, old.step.id, old.lease_token)
    with admin_engine.begin() as connection:
        connection.execute(
            update(RunStep)
            .where(RunStep.id == old.step.id)
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    with pytest.raises(KernelError) as caught:
        service.bind_version(artifact.id, old.step.id, old.lease_token, str(uuid4()))
    assert caught.value.code == "LEASE_LOST"
    assert (
        jobs.finish(
            old.step.id,
            old.lease_token,
            {"table_artifact": str(artifact.id)},
            generated_artifact_ids=[artifact.id],
        )
        is False
    )
    assert ArtifactRepository(runtime_engine).get(actors.owner, artifact.id) is None
