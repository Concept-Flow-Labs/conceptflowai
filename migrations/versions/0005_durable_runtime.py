"""Authoritative linear runs, fenced attempts, outbox history and input pins.

Revision ID: 0005_durable_runtime
Revises: 0004_workflow_publication
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_durable_runtime"
down_revision: str | None = "0004_workflow_publication"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_USER_ID = "NULLIF(current_setting('app.user_id', true), '')::uuid"
CURRENT_WORKSPACE_ID = "NULLIF(current_setting('app.workspace_id', true), '')::uuid"


def upgrade() -> None:
    if not op.get_context().as_sql:
        role = (
            op.get_bind()
            .execute(
                sa.text(
                    "SELECT rolsuper, rolbypassrls, rolcreatedb, rolcreaterole FROM pg_roles "
                    "WHERE rolname = 'conceptflowai_runtime_worker'"
                )
            )
            .first()
        )
        if role is None or any(role):
            raise RuntimeError("Provision the restricted runtime worker role before migrating")
    op.create_table(
        "runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("workflow_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("initiator_user_id", sa.Uuid(), nullable=False),
        sa.Column("definition", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("inputs", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("pinned_dependencies", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("definition_hash", sa.String(length=64), nullable=False),
        sa.Column("execution_hash", sa.String(length=64), nullable=False),
        sa.Column("artifact_snapshots", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("state", sa.String(length=20), server_default="QUEUED", nullable=False),
        sa.Column("state_version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column(
            "outputs", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True
        ),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_reconciled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "definition_hash ~ '^[0-9a-f]{64}$' AND execution_hash ~ "
            "'^[0-9a-f]{64}$' AND request_hash ~ '^[0-9a-f]{64}$'",
            name="ck_runs_hashes",
        ),
        sa.CheckConstraint("jsonb_typeof(artifact_snapshots) = 'array'", name="ck_runs_artifacts"),
        sa.CheckConstraint(
            "jsonb_typeof(definition) = 'object' AND octet_length(definition::text) <= 1048576",
            name="ck_runs_definition",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(inputs) = 'object' AND octet_length(inputs::text) <= 262144",
            name="ck_runs_inputs",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(pinned_dependencies) = 'array' AND "
            "jsonb_array_length(pinned_dependencies) BETWEEN 1 AND 100",
            name="ck_runs_dependencies",
        ),
        sa.CheckConstraint(
            "outputs IS NULL OR (jsonb_typeof(outputs) = 'object' AND "
            "octet_length(outputs::text) <= 262144)",
            name="ck_runs_outputs",
        ),
        sa.CheckConstraint(
            "state <> 'SUCCEEDED' OR (outputs IS NOT NULL AND error_code IS NULL "
            "AND finished_at IS NOT NULL)",
            name="ck_runs_success",
        ),
        sa.CheckConstraint(
            "state IN ('QUEUED','RUNNING','CANCEL_REQUESTED','SUCCEEDED','FAILED','"
            "CANCELLED','EXPIRED')",
            name="ck_runs_state",
        ),
        sa.CheckConstraint("expires_at > created_at", name="ck_runs_expiry"),
        sa.CheckConstraint("max_attempts BETWEEN 1 AND 3", name="ck_runs_attempts"),
        sa.CheckConstraint("state_version > 0", name="ck_runs_state_version"),
        sa.ForeignKeyConstraint(
            ["initiator_user_id"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "workflow_id", "revision"],
            [
                "workflow_revisions.workspace_id",
                "workflow_revisions.workflow_id",
                "workflow_revisions.revision",
            ],
            name="fk_runs_revision",
        ),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "workflow_id", "initiator_user_id", "idempotency_key", name="uq_runs_acceptance"
        ),
        sa.UniqueConstraint("workspace_id", "id", name="uq_runs_workspace_id"),
    )
    op.create_index(
        "ix_runs_owner_list",
        "runs",
        ["workspace_id", "initiator_user_id", "created_at", "id"],
        unique=False,
    )
    op.create_index("ix_runs_reconcile", "runs", ["state", "expires_at"], unique=False)
    op.create_table(
        "run_steps",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("node_id", sa.String(length=100), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("timeout_seconds", sa.Integer(), server_default="60", nullable=False),
        sa.Column("wake_version", sa.Integer(), server_default="1", nullable=False),
        sa.Column(
            "available_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("hard_deadline_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "output", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True
        ),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(state = 'RUNNING' AND lease_token IS NOT NULL AND lease_expires_at "
            "IS NOT NULL AND hard_deadline_at IS NOT NULL) OR (state <> 'RUNNING' "
            "AND lease_token IS NULL AND lease_expires_at IS NULL AND "
            "hard_deadline_at IS NULL)",
            name="ck_run_steps_lease",
        ),
        sa.CheckConstraint(
            "state <> 'SUCCEEDED' OR (output IS NOT NULL AND finished_at IS NOT "
            "NULL AND error_code IS NULL)",
            name="ck_run_steps_success",
        ),
        sa.CheckConstraint(
            "state IN ('PENDING','READY','RUNNING','RETRY_WAIT','SUCCEEDED','FAILED','CANCELLED')",
            name="ck_run_steps_state",
        ),
        sa.CheckConstraint(
            "ordinal >= 0 AND attempts BETWEEN 0 AND 3 AND wake_version >= 1",
            name="ck_run_steps_counts",
        ),
        sa.CheckConstraint(
            "output IS NULL OR octet_length(output::text) <= 262144", name="ck_run_steps_output"
        ),
        sa.CheckConstraint("timeout_seconds BETWEEN 1 AND 1800", name="ck_run_steps_timeout"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "run_id"],
            ["runs.workspace_id", "runs.id"],
            name="fk_run_steps_run",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", "node_id", name="uq_run_steps_node"),
        sa.UniqueConstraint("run_id", "ordinal", name="uq_run_steps_ordinal"),
        sa.UniqueConstraint("workspace_id", "run_id", "id", name="uq_run_steps_workspace_id"),
    )
    op.create_index(
        "ix_run_steps_claim", "run_steps", ["state", "available_at", "run_id"], unique=False
    )
    op.create_index("ix_run_steps_lease", "run_steps", ["state", "lease_expires_at"], unique=False)
    op.create_table(
        "step_attempts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("step_id", sa.Uuid(), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("worker_id", sa.String(length=100), nullable=False),
        sa.Column("lease_token", sa.Uuid(), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("input_digest", sa.String(length=64), nullable=True),
        sa.Column(
            "output", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True
        ),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "heartbeat_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("hard_deadline_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "input_digest IS NULL OR input_digest ~ '^[0-9a-f]{64}$'",
            name="ck_step_attempts_digest",
        ),
        sa.CheckConstraint(
            "state <> 'SUCCEEDED' OR (output IS NOT NULL AND finished_at IS NOT "
            "NULL AND error_code IS NULL AND input_digest IS NOT NULL)",
            name="ck_step_attempts_success",
        ),
        sa.CheckConstraint(
            "state IN ('RUNNING','SUCCEEDED','FAILED','CANCELLED')", name="ck_step_attempts_state"
        ),
        sa.CheckConstraint("attempt_number BETWEEN 1 AND 3", name="ck_step_attempts_number"),
        sa.CheckConstraint(
            "output IS NULL OR octet_length(output::text) <= 262144", name="ck_step_attempts_output"
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "run_id", "step_id"],
            ["run_steps.workspace_id", "run_steps.run_id", "run_steps.id"],
            name="fk_step_attempts_step",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("step_id", "attempt_number", name="uq_step_attempts_number"),
    )
    op.create_table(
        "runtime_outbox",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("step_id", sa.Uuid(), nullable=False),
        sa.Column("wake_version", sa.Integer(), nullable=False),
        sa.Column(
            "available_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(lease_token IS NULL) = (lease_expires_at IS NULL)", name="ck_runtime_outbox_lease"
        ),
        sa.CheckConstraint("wake_version >= 1 AND attempts >= 0", name="ck_runtime_outbox_counts"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "run_id", "step_id"],
            ["run_steps.workspace_id", "run_steps.run_id", "run_steps.id"],
            name="fk_runtime_outbox_step",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("step_id", "wake_version", name="uq_runtime_outbox_wakeup"),
    )
    op.create_index(
        "ix_runtime_outbox_due",
        "runtime_outbox",
        ["delivered_at", "available_at", "lease_expires_at"],
        unique=False,
    )
    op.create_table(
        "run_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=40), nullable=False),
        sa.Column("state", sa.String(length=20), nullable=False),
        sa.Column("step_id", sa.Uuid(), nullable=True),
        sa.Column("node_id", sa.String(length=100), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("sequence > 0", name="ck_run_events_sequence"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "run_id"],
            ["runs.workspace_id", "runs.id"],
            name="fk_run_events_run",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", "sequence", name="uq_run_events_sequence"),
    )
    op.create_table(
        "artifact_references",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("artifact_id", sa.Uuid(), nullable=False),
        sa.Column("purpose", sa.String(length=16), server_default="input", nullable=False),
        sa.Column("required_until", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("purpose = 'input'", name="ck_artifact_references_purpose"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "artifact_id"],
            ["artifacts.workspace_id", "artifacts.id"],
            name="fk_artifact_references_artifact",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "run_id"],
            ["runs.workspace_id", "runs.id"],
            name="fk_artifact_references_run",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", "artifact_id", name="uq_artifact_references_input"),
    )
    op.create_index(
        "ix_artifact_references_retention",
        "artifact_references",
        ["artifact_id", "required_until"],
        unique=False,
    )
    op.create_table(
        "runtime_workspace_capacity",
        sa.Column(
            "workspace_id",
            sa.Uuid(),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("active_runs", sa.Integer(), server_default="0", nullable=False),
        sa.CheckConstraint("active_runs BETWEEN 0 AND 10", name="ck_runtime_capacity_count"),
    )
    op.execute("ALTER TABLE runtime_workspace_capacity ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE runtime_workspace_capacity FORCE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON TABLE runtime_workspace_capacity FROM PUBLIC")
    op.execute(
        "GRANT SELECT,INSERT,UPDATE ON TABLE runtime_workspace_capacity TO conceptflowai_app"
    )
    op.execute(
        "GRANT SELECT,UPDATE ON TABLE runtime_workspace_capacity TO conceptflowai_runtime_worker"
    )
    capacity_member = (
        "EXISTS(SELECT 1 FROM memberships JOIN users ON users.id=memberships.user_id "
        "WHERE memberships.workspace_id=runtime_workspace_capacity.workspace_id "
        f"AND memberships.user_id={CURRENT_USER_ID} AND users.active "
        "AND role IN ('owner','admin','builder','operator'))"
    )
    op.execute(
        "CREATE POLICY runtime_capacity_member ON runtime_workspace_capacity FOR ALL "
        f"TO conceptflowai_app USING({capacity_member}) WITH CHECK({capacity_member})"
    )
    op.execute(
        "CREATE POLICY runtime_capacity_worker ON runtime_workspace_capacity FOR ALL "
        "TO conceptflowai_runtime_worker USING(true) WITH CHECK(true)"
    )
    op.create_index("ix_runs_reconcile_fair", "runs", ["state", "last_reconciled_at", "created_at"])
    tables = (
        "runs",
        "run_steps",
        "step_attempts",
        "runtime_outbox",
        "run_events",
        "artifact_references",
    )
    for table in tables:
        op.execute(f"REVOKE ALL ON TABLE {table} FROM PUBLIC")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"GRANT SELECT ON TABLE {table} TO conceptflowai_app, conceptflowai_runtime_worker"
        )
        op.execute(
            f"CREATE POLICY {table}_worker ON {table} FOR ALL "
            "TO conceptflowai_runtime_worker USING (true) WITH CHECK (true)"
        )
        if table == "runs":
            owner = (
                f"initiator_user_id = {CURRENT_USER_ID} "
                f"AND ({CURRENT_WORKSPACE_ID} IS NULL "
                f"OR workspace_id = {CURRENT_WORKSPACE_ID}) "
                "AND EXISTS (SELECT 1 FROM memberships JOIN users "
                "ON users.id=memberships.user_id "
                "WHERE memberships.workspace_id=runs.workspace_id "
                f"AND memberships.user_id={CURRENT_USER_ID} AND users.active)"
            )
        else:
            owner = (
                f"EXISTS (SELECT 1 FROM runs WHERE runs.id = {table}.run_id "
                f"AND runs.workspace_id = {table}.workspace_id "
                f"AND runs.initiator_user_id = {CURRENT_USER_ID})"
            )
        starter = owner + (
            " AND EXISTS (SELECT 1 FROM memberships "
            f"WHERE memberships.workspace_id={table}.workspace_id "
            f"AND memberships.user_id={CURRENT_USER_ID} "
            "AND role IN ('owner','admin','builder','operator'))"
        )
        op.execute(
            f"CREATE POLICY {table}_owner_read ON {table} FOR SELECT "
            f"TO conceptflowai_app USING ({owner})"
        )
        if table != "step_attempts":
            check = starter
            if table == "runs":
                check += (
                    " AND state='QUEUED' AND state_version=1 AND outputs IS NULL "
                    "AND error_code IS NULL AND started_at IS NULL AND finished_at IS NULL"
                )
            elif table == "artifact_references":
                check += (
                    " AND EXISTS(SELECT 1 FROM runs "
                    "WHERE runs.id=artifact_references.run_id "
                    "AND artifact_references.required_until <= runs.expires_at)"
                )
            op.execute(f"GRANT INSERT ON TABLE {table} TO conceptflowai_app")
            op.execute(
                f"CREATE POLICY {table}_starter_create ON {table} FOR INSERT "
                f"TO conceptflowai_app WITH CHECK ({check})"
            )
        if table == "runs":
            op.execute(
                "GRANT UPDATE(state,state_version,finished_at) ON TABLE runs TO conceptflowai_app"
            )
            op.execute(
                "CREATE POLICY runs_owner_cancel ON runs FOR UPDATE "
                f"TO conceptflowai_app USING({starter}) WITH CHECK({starter} "
                "AND state IN ('CANCEL_REQUESTED','CANCELLED'))"
            )
        elif table == "run_steps":
            op.execute("GRANT UPDATE(state,finished_at) ON TABLE run_steps TO conceptflowai_app")
            op.execute(
                "CREATE POLICY run_steps_owner_cancel ON run_steps FOR UPDATE "
                f"TO conceptflowai_app USING({starter} "
                "AND state IN ('PENDING','READY','RETRY_WAIT')) "
                f"WITH CHECK({starter} AND state='CANCELLED')"
            )
        elif table == "artifact_references":
            op.execute("GRANT DELETE ON TABLE artifact_references TO conceptflowai_app")
            op.execute(
                "CREATE POLICY artifact_references_owner_release ON artifact_references "
                f"FOR DELETE TO conceptflowai_app USING ({starter})"
            )
    op.execute("GRANT USAGE ON SCHEMA public TO conceptflowai_runtime_worker")
    op.execute(
        "GRANT INSERT ON TABLE step_attempts,runtime_outbox,run_events "
        "TO conceptflowai_runtime_worker"
    )
    op.execute("GRANT DELETE ON TABLE artifact_references TO conceptflowai_runtime_worker")
    op.execute(
        "GRANT UPDATE(state,state_version,outputs,error_code,started_at,finished_at,"
        "last_reconciled_at) "
        "ON TABLE runs TO conceptflowai_runtime_worker"
    )
    op.execute(
        "GRANT UPDATE(state,attempts,wake_version,available_at,lease_token,"
        "lease_expires_at,hard_deadline_at,output,error_code,started_at,finished_at) "
        "ON TABLE run_steps TO conceptflowai_runtime_worker"
    )
    op.execute(
        "GRANT UPDATE(state,input_digest,output,error_code,heartbeat_at,finished_at) "
        "ON TABLE step_attempts TO conceptflowai_runtime_worker"
    )
    op.execute(
        "GRANT UPDATE(attempts,available_at,lease_token,lease_expires_at,delivered_at) "
        "ON TABLE runtime_outbox TO conceptflowai_runtime_worker"
    )
    op.execute("GRANT SELECT(id,active) ON TABLE users TO conceptflowai_runtime_worker")
    op.execute(
        "GRANT SELECT(workspace_id,user_id,role) ON TABLE memberships "
        "TO conceptflowai_runtime_worker"
    )
    op.execute(
        "CREATE POLICY memberships_runtime_authorization ON memberships FOR SELECT "
        "TO conceptflowai_runtime_worker USING(true)"
    )
    op.execute(
        "GRANT SELECT(id,workspace_id,owner_user_id,state,expires_at,object_version_id,"
        "verified_sha256,verified_size_bytes) ON TABLE artifacts TO conceptflowai_runtime_worker"
    )
    op.execute(
        "CREATE POLICY artifacts_runtime_input ON artifacts FOR SELECT "
        "TO conceptflowai_runtime_worker USING(EXISTS(SELECT 1 FROM artifact_references "
        "WHERE artifact_references.artifact_id=artifacts.id "
        "AND artifact_references.workspace_id=artifacts.workspace_id "
        "AND required_until > clock_timestamp()))"
    )
    op.execute("GRANT SELECT ON TABLE artifact_references TO conceptflowai_artifact_worker")
    op.execute(
        "CREATE POLICY artifact_references_retention ON artifact_references FOR SELECT "
        "TO conceptflowai_artifact_worker USING(true)"
    )
    op.execute("""
        CREATE FUNCTION runtime_snapshot_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN
        IF TG_TABLE_NAME='runs' THEN
            IF NEW.state IS DISTINCT FROM OLD.state AND NOT (
                (OLD.state='QUEUED' AND NEW.state IN ('RUNNING','CANCELLED','FAILED','EXPIRED')) OR
                (OLD.state='RUNNING' AND NEW.state IN
                    ('CANCEL_REQUESTED','SUCCEEDED','FAILED','EXPIRED')) OR
                (OLD.state='CANCEL_REQUESTED' AND NEW.state IN ('CANCELLED','FAILED','EXPIRED'))
            ) THEN
                RAISE EXCEPTION 'Invalid run transition' USING ERRCODE='23514';
            END IF;
            IF NEW.state_version < OLD.state_version OR NEW.state_version > OLD.state_version+1
                OR (NEW.state IS DISTINCT FROM OLD.state
                    AND NEW.state_version <> OLD.state_version+1) THEN
                RAISE EXCEPTION 'Invalid run state version' USING ERRCODE='23514';
            END IF;
            IF ROW(NEW.workspace_id,NEW.workflow_id,NEW.revision,NEW.initiator_user_id,
                NEW.definition,NEW.definition_hash,NEW.execution_hash,NEW.pinned_dependencies,
                NEW.inputs,NEW.artifact_snapshots,NEW.max_attempts,NEW.idempotency_key,
                NEW.request_hash,NEW.created_at,NEW.expires_at)
                IS DISTINCT FROM ROW(OLD.workspace_id,OLD.workflow_id,OLD.revision,
                OLD.initiator_user_id,OLD.definition,OLD.definition_hash,OLD.execution_hash,
                OLD.pinned_dependencies,OLD.inputs,OLD.artifact_snapshots,OLD.max_attempts,
                OLD.idempotency_key,OLD.request_hash,OLD.created_at,OLD.expires_at) THEN
                RAISE EXCEPTION 'Run snapshots are immutable' USING ERRCODE='42501';
            END IF;
            IF OLD.state IN ('SUCCEEDED','FAILED','CANCELLED','EXPIRED')
                AND NEW IS DISTINCT FROM OLD THEN
                RAISE EXCEPTION 'Terminal runs are immutable' USING ERRCODE='42501';
            END IF;
        ELSIF TG_TABLE_NAME='run_steps' THEN
            IF NEW.state IS DISTINCT FROM OLD.state AND NOT (
                (OLD.state='PENDING' AND NEW.state IN ('READY','FAILED','CANCELLED')) OR
                (OLD.state='READY' AND NEW.state IN ('RUNNING','FAILED','CANCELLED')) OR
                (OLD.state='RUNNING' AND NEW.state IN
                    ('SUCCEEDED','RETRY_WAIT','FAILED','CANCELLED')) OR
                (OLD.state='RETRY_WAIT' AND NEW.state IN ('READY','FAILED','CANCELLED'))
            ) THEN
                RAISE EXCEPTION 'Invalid step transition' USING ERRCODE='23514';
            END IF;
            IF ROW(NEW.workspace_id,NEW.run_id,NEW.node_id,NEW.ordinal,NEW.timeout_seconds)
                IS DISTINCT FROM ROW(OLD.workspace_id,OLD.run_id,OLD.node_id,
                OLD.ordinal,OLD.timeout_seconds) THEN
                RAISE EXCEPTION 'Step identity is immutable' USING ERRCODE='42501';
            END IF;
            IF OLD.state IN ('SUCCEEDED','FAILED','CANCELLED') AND NEW IS DISTINCT FROM OLD THEN
                RAISE EXCEPTION 'Terminal steps are immutable' USING ERRCODE='42501';
            END IF;
        ELSE
            IF OLD.input_digest IS NOT NULL
                AND NEW.input_digest IS DISTINCT FROM OLD.input_digest THEN
                RAISE EXCEPTION 'Resolved input digest is immutable' USING ERRCODE='42501';
            END IF;
            IF OLD.state <> 'RUNNING' AND NEW IS DISTINCT FROM OLD THEN
                RAISE EXCEPTION 'Finished attempts are immutable' USING ERRCODE='42501';
            END IF;
        END IF;
        RETURN NEW;
        END $$
    """)
    op.execute("REVOKE ALL ON FUNCTION runtime_snapshot_guard() FROM PUBLIC")
    for table in ("runs", "run_steps", "step_attempts"):
        op.execute(
            f"CREATE TRIGGER {table}_snapshot_guard BEFORE UPDATE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION runtime_snapshot_guard()"
        )


def downgrade() -> None:
    op.execute("DROP POLICY artifacts_runtime_input ON artifacts")
    op.execute("DROP POLICY memberships_runtime_authorization ON memberships")
    op.execute("REVOKE SELECT(id,active) ON TABLE users FROM conceptflowai_runtime_worker")
    op.execute(
        "REVOKE SELECT(workspace_id,user_id,role) ON TABLE memberships "
        "FROM conceptflowai_runtime_worker"
    )
    op.execute(
        "REVOKE SELECT(id,workspace_id,owner_user_id,state,expires_at,object_version_id,"
        "verified_sha256,verified_size_bytes) ON TABLE artifacts FROM conceptflowai_runtime_worker"
    )
    for table in ("step_attempts", "run_steps", "runs"):
        op.execute(f"DROP TRIGGER {table}_snapshot_guard ON {table}")
    op.execute("DROP FUNCTION runtime_snapshot_guard()")
    op.drop_table("runtime_workspace_capacity")
    for table in (
        "artifact_references",
        "run_events",
        "runtime_outbox",
        "step_attempts",
        "run_steps",
        "runs",
    ):
        op.drop_table(table)
