"""Fenced generated table/PDF artifacts with immutable run provenance.

Revision ID: 0006_generated_artifacts
Revises: 0005_durable_runtime
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006_generated_artifacts"
down_revision: str | None = "0005_durable_runtime"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_USER = "NULLIF(current_setting('app.user_id', true), '')::uuid"
CURRENT_WORKSPACE = "NULLIF(current_setting('app.workspace_id', true), '')::uuid"


def _worker_fence() -> str:
    return (
        "EXISTS (SELECT 1 FROM runs JOIN run_steps ON run_steps.run_id=runs.id "
        "AND run_steps.workspace_id=runs.workspace_id JOIN step_attempts "
        "ON step_attempts.step_id=run_steps.id AND step_attempts.run_id=runs.id "
        "AND step_attempts.workspace_id=runs.workspace_id "
        "WHERE runs.id=artifacts.generated_run_id "
        "AND runs.workspace_id=artifacts.workspace_id "
        "AND runs.initiator_user_id=artifacts.owner_user_id AND runs.state='RUNNING' "
        "AND runs.expires_at>clock_timestamp() "
        "AND run_steps.id=artifacts.generated_step_id AND run_steps.state='RUNNING' "
        "AND run_steps.lease_expires_at>clock_timestamp() "
        "AND run_steps.hard_deadline_at>clock_timestamp() "
        "AND step_attempts.id=artifacts.generated_attempt_id AND step_attempts.state='RUNNING' "
        "AND step_attempts.lease_token=run_steps.lease_token "
        "AND EXISTS (SELECT 1 FROM memberships JOIN users ON users.id=memberships.user_id "
        "WHERE memberships.workspace_id=runs.workspace_id "
        "AND memberships.user_id=runs.initiator_user_id AND users.active "
        "AND memberships.role IN ('owner','admin','builder','operator')))"
    )


def upgrade() -> None:
    for table in ("run_steps", "step_attempts"):
        op.add_column(
            table, sa.Column("error_details", postgresql.JSONB(none_as_null=True), nullable=True)
        )
        op.create_check_constraint(
            f"ck_{table}_error_details",
            table,
            "error_details IS NULL OR (jsonb_typeof(error_details) = 'object' "
            "AND octet_length(error_details::text) <= 4096)",
        )
        op.execute(f"GRANT UPDATE(error_details) ON TABLE {table} TO conceptflowai_runtime_worker")
    op.add_column(
        "artifacts", sa.Column("origin", sa.String(16), nullable=False, server_default="UPLOAD")
    )
    op.add_column(
        "artifacts",
        sa.Column("profile", sa.String(32), nullable=False, server_default="csv-upload-v1"),
    )
    for column in ("generated_run_id", "generated_step_id", "generated_attempt_id"):
        op.add_column("artifacts", sa.Column(column, sa.Uuid(), nullable=True))
    op.add_column("artifacts", sa.Column("generated_output_name", sa.String(64), nullable=True))
    op.drop_constraint("ck_artifacts_state", "artifacts", type_="check")
    op.drop_constraint("ck_artifacts_media_type", "artifacts", type_="check")
    op.create_check_constraint(
        "ck_artifacts_state",
        "artifacts",
        "state IN ('UPLOADING', 'SCAN_PENDING', 'SCANNING', 'READY', 'REJECTED', "
        "'EXPIRED', 'STAGING')",
    )
    op.create_check_constraint(
        "ck_artifacts_media_type",
        "artifacts",
        "(origin = 'UPLOAD' AND profile = 'csv-upload-v1' AND media_type = 'text/csv') OR "
        "(origin = 'GENERATED' AND ((profile = 'table-json-v1' AND "
        "media_type = 'application/vnd.conceptflowai.table+json') OR "
        "(profile = 'pdf-report-v1' AND media_type = 'application/pdf')))",
    )
    op.create_check_constraint(
        "ck_artifacts_origin",
        "artifacts",
        "(origin = 'UPLOAD' AND state <> 'STAGING' AND generated_run_id IS NULL "
        "AND generated_step_id IS NULL AND generated_attempt_id IS NULL "
        "AND generated_output_name IS NULL) OR (origin = 'GENERATED' "
        "AND state IN ('STAGING','READY','EXPIRED') AND generated_run_id IS NOT NULL "
        "AND generated_step_id IS NOT NULL AND generated_attempt_id IS NOT NULL "
        "AND generated_output_name IS NOT NULL "
        "AND generated_output_name ~ '^[a-z][a-z0-9_]{0,63}$')",
    )
    op.create_check_constraint(
        "ck_artifacts_generated_preview",
        "artifacts",
        "origin <> 'GENERATED' OR (preview IS NULL OR (jsonb_typeof(preview) = 'object' "
        "AND octet_length(preview::text) <= 65536))",
    )
    op.create_unique_constraint(
        "uq_artifacts_generated_output",
        "artifacts",
        ["generated_attempt_id", "generated_output_name"],
    )
    op.create_unique_constraint(
        "uq_step_attempts_workspace_id",
        "step_attempts",
        ["workspace_id", "run_id", "step_id", "id"],
    )
    op.create_foreign_key(
        "fk_artifacts_generated_run",
        "artifacts",
        "runs",
        ["workspace_id", "generated_run_id"],
        ["workspace_id", "id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_artifacts_generated_step",
        "artifacts",
        "run_steps",
        ["workspace_id", "generated_run_id", "generated_step_id"],
        ["workspace_id", "run_id", "id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_artifacts_generated_attempt",
        "artifacts",
        "step_attempts",
        ["workspace_id", "generated_run_id", "generated_step_id", "generated_attempt_id"],
        ["workspace_id", "run_id", "step_id", "id"],
        ondelete="CASCADE",
    )
    op.execute("DROP POLICY artifacts_owner_read ON artifacts")
    owner = (
        f"owner_user_id={CURRENT_USER} AND ({CURRENT_WORKSPACE} IS NULL "
        f"OR workspace_id={CURRENT_WORKSPACE}) "
        "AND EXISTS(SELECT 1 FROM memberships JOIN users ON users.id=memberships.user_id "
        "WHERE memberships.workspace_id=artifacts.workspace_id "
        f"AND memberships.user_id={CURRENT_USER} AND users.active)"
    )
    op.execute(
        "CREATE POLICY artifacts_owner_read ON artifacts FOR SELECT TO conceptflowai_app "
        f"USING ({owner} AND (origin='UPLOAD' OR (state<>'STAGING' AND EXISTS("
        "SELECT 1 FROM run_steps WHERE run_steps.id=artifacts.generated_step_id "
        "AND run_steps.workspace_id=artifacts.workspace_id AND run_steps.state='SUCCEEDED'))))"
    )
    # The old upload policy is preserved as a restrictive policy: API INSERTs
    # cannot exploit the broader generated media/state constraints.
    op.execute(
        "CREATE POLICY artifacts_upload_only ON artifacts AS RESTRICTIVE FOR INSERT "
        "TO conceptflowai_app WITH CHECK(origin='UPLOAD' AND profile='csv-upload-v1' "
        "AND media_type='text/csv')"
    )
    op.execute("DROP POLICY artifacts_runtime_input ON artifacts")
    op.execute("GRANT SELECT ON TABLE artifacts TO conceptflowai_runtime_worker")
    op.execute(
        "CREATE POLICY artifacts_runtime_read ON artifacts FOR SELECT TO "
        "conceptflowai_runtime_worker "
        "USING ((origin='GENERATED' AND EXISTS(SELECT 1 FROM runs WHERE "
        "runs.id=artifacts.generated_run_id AND runs.workspace_id=artifacts.workspace_id)) "
        "OR EXISTS(SELECT 1 FROM artifact_references WHERE "
        "artifact_references.artifact_id=artifacts.id AND "
        "artifact_references.workspace_id=artifacts.workspace_id "
        "AND required_until>clock_timestamp()))"
    )
    op.execute(
        "GRANT INSERT ON TABLE artifacts,artifact_references TO conceptflowai_runtime_worker"
    )
    op.execute(
        "GRANT "
        "UPDATE(object_version_id,state,verified_sha256,verified_size_bytes,scan_policy) "
        "ON TABLE artifacts TO conceptflowai_runtime_worker"
    )
    fence = _worker_fence()
    op.execute(
        "CREATE POLICY artifacts_generated_stage ON artifacts FOR INSERT TO "
        "conceptflowai_runtime_worker "
        f"WITH CHECK(origin='GENERATED' AND state='STAGING' AND object_version_id IS NULL "
        "AND verified_sha256 IS NULL AND verified_size_bytes IS NULL AND scan_policy IS NULL "
        f"AND error_code IS NULL AND {fence})"
    )
    op.execute(
        "CREATE POLICY artifacts_generated_publish ON artifacts FOR UPDATE TO "
        "conceptflowai_runtime_worker "
        f"USING(origin='GENERATED' AND state='STAGING' AND {fence}) "
        f"WITH CHECK(origin='GENERATED' AND state IN ('STAGING','READY') AND {fence})"
    )
    op.execute("""
        CREATE FUNCTION generated_artifact_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN
        IF ROW(NEW.origin,NEW.profile,NEW.generated_run_id,NEW.generated_step_id,
            NEW.generated_attempt_id,NEW.generated_output_name) IS DISTINCT FROM
            ROW(OLD.origin,OLD.profile,OLD.generated_run_id,OLD.generated_step_id,
            OLD.generated_attempt_id,OLD.generated_output_name) THEN
            RAISE EXCEPTION 'Artifact provenance is immutable' USING ERRCODE='42501';
        END IF;
        IF current_user='conceptflowai_runtime_worker' THEN
            IF OLD.origin<>'GENERATED' OR OLD.state<>'STAGING'
                OR NEW.state NOT IN ('STAGING','READY') THEN
                RAISE EXCEPTION 'Only current generated artifacts may publish'
                    USING ERRCODE='42501';
            END IF;
            IF OLD.object_version_id IS NOT NULL AND
                NEW.object_version_id IS DISTINCT FROM OLD.object_version_id THEN
                RAISE EXCEPTION 'Generated object version is immutable' USING ERRCODE='42501';
            END IF;
        ELSIF current_user='conceptflowai_artifact_worker' AND OLD.origin='GENERATED' THEN
            IF NEW.state NOT IN (OLD.state,'EXPIRED') THEN
                RAISE EXCEPTION 'Generated content is published by its runtime attempt'
                    USING ERRCODE='42501';
            END IF;
        END IF;
        RETURN NEW; END $$
    """)
    op.execute("REVOKE ALL ON FUNCTION generated_artifact_guard() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER generated_artifact_guard BEFORE UPDATE ON artifacts FOR EACH "
        "ROW EXECUTE FUNCTION generated_artifact_guard()"
    )

    op.execute("""
        CREATE FUNCTION generated_artifact_committed() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN
        IF NEW.origin='GENERATED' AND NEW.state='READY' AND NOT EXISTS(
            SELECT 1 FROM public.run_steps s JOIN public.step_attempts a
            ON a.step_id=s.id AND a.run_id=s.run_id AND a.workspace_id=s.workspace_id
            WHERE s.id=NEW.generated_step_id AND s.run_id=NEW.generated_run_id
            AND s.workspace_id=NEW.workspace_id AND s.state='SUCCEEDED'
            AND a.id=NEW.generated_attempt_id AND a.state='SUCCEEDED'
            AND a.output=s.output AND (s.output->>'artifact_id'=NEW.id::text
                OR s.output->>'table_artifact'=NEW.id::text)
        ) THEN
            RAISE EXCEPTION 'Generated publication requires committed step success'
                USING ERRCODE='23514';
        END IF;
        RETURN NEW; END $$
    """)
    op.execute("REVOKE ALL ON FUNCTION generated_artifact_committed() FROM PUBLIC")
    op.execute(
        "CREATE CONSTRAINT TRIGGER generated_artifact_committed AFTER INSERT OR UPDATE "
        "ON artifacts DEFERRABLE INITIALLY DEFERRED FOR EACH ROW "
        "EXECUTE FUNCTION generated_artifact_committed()"
    )


def downgrade() -> None:
    if not op.get_context().as_sql and op.get_bind().scalar(
        sa.text("SELECT EXISTS(SELECT 1 FROM artifacts WHERE origin='GENERATED')")
    ):
        raise RuntimeError("Remove generated artifacts deliberately before reverting their schema")
    for table in ("run_steps", "step_attempts"):
        op.execute(
            f"REVOKE UPDATE(error_details) ON TABLE {table} FROM conceptflowai_runtime_worker"
        )
        op.drop_constraint(f"ck_{table}_error_details", table, type_="check")
        op.drop_column(table, "error_details")
    op.execute("DROP TRIGGER generated_artifact_committed ON artifacts")
    op.execute("DROP FUNCTION generated_artifact_committed()")
    op.execute("DROP TRIGGER generated_artifact_guard ON artifacts")
    op.execute("DROP FUNCTION generated_artifact_guard()")
    for policy in (
        "artifacts_generated_publish",
        "artifacts_generated_stage",
        "artifacts_runtime_read",
        "artifacts_upload_only",
        "artifacts_owner_read",
    ):
        op.execute(f"DROP POLICY {policy} ON artifacts")
    op.execute(
        "REVOKE INSERT ON TABLE artifacts,artifact_references FROM conceptflowai_runtime_worker"
    )
    op.execute(
        "REVOKE "
        "UPDATE(object_version_id,state,verified_sha256,verified_size_bytes,scan_policy) "
        "ON TABLE artifacts FROM conceptflowai_runtime_worker"
    )
    op.execute("REVOKE SELECT ON TABLE artifacts FROM conceptflowai_runtime_worker")
    op.execute(
        "GRANT "
        "SELECT(id,workspace_id,owner_user_id,state,expires_at,object_version_id,"
        "verified_sha256,verified_size_bytes) "
        "ON TABLE artifacts TO conceptflowai_runtime_worker"
    )
    op.execute(
        "CREATE POLICY artifacts_runtime_input ON artifacts FOR SELECT TO "
        "conceptflowai_runtime_worker USING(EXISTS(SELECT 1 FROM artifact_references "
        "WHERE artifact_references.artifact_id=artifacts.id AND "
        "artifact_references.workspace_id=artifacts.workspace_id AND "
        "required_until>clock_timestamp()))"
    )
    op.execute(
        "CREATE POLICY artifacts_owner_read ON artifacts FOR SELECT TO conceptflowai_app "
        f"USING(owner_user_id={CURRENT_USER} AND ({CURRENT_WORKSPACE} IS NULL "
        f"OR workspace_id={CURRENT_WORKSPACE}) AND EXISTS(SELECT 1 FROM memberships "
        "JOIN users ON users.id=memberships.user_id "
        "WHERE memberships.workspace_id=artifacts.workspace_id "
        f"AND memberships.user_id={CURRENT_USER} AND users.active))"
    )
    for name in (
        "fk_artifacts_generated_attempt",
        "fk_artifacts_generated_step",
        "fk_artifacts_generated_run",
    ):
        op.drop_constraint(name, "artifacts", type_="foreignkey")
    for name in ("ck_artifacts_origin", "ck_artifacts_generated_preview"):
        op.drop_constraint(name, "artifacts", type_="check")
    op.drop_constraint("uq_artifacts_generated_output", "artifacts", type_="unique")
    op.drop_constraint("uq_step_attempts_workspace_id", "step_attempts", type_="unique")
    op.drop_constraint("ck_artifacts_media_type", "artifacts", type_="check")
    op.drop_constraint("ck_artifacts_state", "artifacts", type_="check")
    op.create_check_constraint("ck_artifacts_media_type", "artifacts", "media_type='text/csv'")
    op.create_check_constraint(
        "ck_artifacts_state",
        "artifacts",
        "state IN ('UPLOADING','SCAN_PENDING','SCANNING','READY','REJECTED','EXPIRED')",
    )
    for column in (
        "generated_output_name",
        "generated_attempt_id",
        "generated_step_id",
        "generated_run_id",
        "profile",
        "origin",
    ):
        op.drop_column("artifacts", column)
