"""Fresh least-privileged scanner sessions survive generic-plan upload commits."""

import hashlib
import os
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

from conceptflowai.artifacts.repository import ArtifactJobs, ArtifactRepository
from conceptflowai.auth.oidc import VerifiedIdentity
from conceptflowai.auth.store import AuthStore
from conceptflowai.db import create_database_engine
from conceptflowai.tenancy.repository import TenancyRepository
from tests.integration.conftest import disposable_identity_database

pytestmark = pytest.mark.integration
DATA = b"region,revenue\nNorth,10.50\n"
DIGEST = hashlib.sha256(DATA).hexdigest()


@pytest.mark.parametrize("plan_mode", ["force_custom_plan", "force_generic_plan"])
def test_fresh_scanner_repeated_upload_commits_need_no_runtime_table_privileges(
    plan_mode: str,
) -> None:
    # A fresh database and dedicated scanner connection avoid warming the
    # PL/pgSQL cache as an administrator or inheriting another test's session.
    with disposable_identity_database() as database:
        configured = os.environ.get("ARTIFACT_DATABASE_URL")
        worker_url = (
            make_url(configured)
            if configured
            else database.runtime_engine.url.set(
                username="conceptflowai_artifact_worker",
                password="conceptflowai-artifact-worker-local",
            )
        )
        worker = create_database_engine(
            worker_url.set(database=database.admin_engine.url.database).render_as_string(
                hide_password=False
            )
        )
        try:
            with worker.connect() as connection:
                assert connection.scalar(text("SELECT current_user")) == (
                    "conceptflowai_artifact_worker"
                )
                for table in ("public.run_steps", "public.step_attempts"):
                    assert (
                        connection.scalar(
                            text("SELECT has_any_column_privilege(current_user,:table,'SELECT')"),
                            {"table": table},
                        )
                        is False
                    )
                # Fixed parametrized constants only. Session state belongs to
                # this dedicated engine and is destroyed in finally below.
                connection.execute(text("SET SESSION plan_cache_mode=" + plan_mode))
                connection.commit()
            owner = (
                AuthStore(database.runtime_engine)
                .sign_in(
                    VerifiedIdentity("scanner-trigger-regression", uuid4().hex, None, False), 600
                )[1]
                .user_id
            )
            workspace = TenancyRepository(database.runtime_engine).list_workspaces(owner)[0].id
            artifacts, jobs = ArtifactRepository(database.runtime_engine), ArtifactJobs(worker)
            for _ in range(8):
                artifact = artifacts.reserve(
                    owner,
                    workspace,
                    "synthetic.csv",
                    "text/csv",
                    len(DATA),
                    DIGEST,
                    uuid4().hex,
                    "a" * 64,
                    600,
                    86400,
                )
                version = uuid4().hex
                artifacts.finalize(owner, artifact.id, version)
                claimed = jobs.claim()
                assert claimed is not None and claimed.id == artifact.id
                assert claimed.origin == "UPLOAD" and claimed.lease_token is not None
                assert jobs.finish(
                    claimed.id,
                    claimed.lease_token,
                    preview={"columns": ["region", "revenue"], "rows": [["North", "10.50"]]},
                    sha256=DIGEST,
                    size_bytes=len(DATA),
                    scan_policy="csv-structural-v1",
                )
                ready = artifacts.get(owner, artifact.id)
                assert ready is not None and ready.state == "READY"
                assert ready.object_version_id == version and ready.verified_sha256 == DIGEST
        finally:
            worker.dispose()
