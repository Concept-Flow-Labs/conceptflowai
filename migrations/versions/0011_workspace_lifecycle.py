"""Owner-reviewed workspace lifecycle fence; physical purge remains separate.

Revision ID: 0011_workspace_lifecycle
Revises: 0010_scheduling_inputs
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011_workspace_lifecycle"
down_revision: str | None = "0010_scheduling_inputs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ACTOR = "NULLIF(current_setting('app.user_id',true),'')::uuid"
HELPER = "conceptflowai_operations_authorizer"
WORKERS = (
    "conceptflowai_runtime_worker",
    "conceptflowai_artifact_worker",
    "conceptflowai_planning_worker",
    "conceptflowai_delivery_worker",
    "conceptflowai_scheduler_worker",
)
CONTENT = (
    "artifact_references",
    "artifacts",
    "delivery_approvals",
    "delivery_attempts",
    "delivery_effects",
    "delivery_events",
    "delivery_quota_windows",
    "delivery_recipient_bindings",
    "delivery_standing_authorizations",
    "delivery_workspace_quota_windows",
    "input_collections",
    "input_items",
    "planning_attempts",
    "planning_budget_windows",
    "planning_jobs",
    "planning_payloads",
    "run_events",
    "run_input_assignments",
    "run_steps",
    "runs",
    "runtime_outbox",
    "runtime_workspace_capacity",
    "schedule_bindings",
    "schedule_occurrences",
    "step_attempts",
    "workflow_drafts",
    "workflow_revisions",
    "workflows",
)


def upgrade() -> None:
    op.add_column(
        "workspaces",
        sa.Column("lifecycle_state", sa.String(16), nullable=False, server_default="ACTIVE"),
    )
    op.add_column(
        "workspaces",
        sa.Column("lifecycle_version", sa.Integer(), nullable=False, server_default="1"),
    )
    op.create_check_constraint(
        "ck_workspaces_lifecycle",
        "workspaces",
        "lifecycle_state IN ('ACTIVE','DELETING') AND lifecycle_version>0",
    )
    op.execute("""

CREATE TABLE workspace_deletion_jobs (
	id UUID NOT NULL,
	workspace_id UUID NOT NULL,
	owner_user_id UUID NOT NULL,
	generation UUID NOT NULL,
	policy_version VARCHAR(64) NOT NULL,
	state VARCHAR(16) NOT NULL,
	phase VARCHAR(32) NOT NULL,
	state_version INTEGER NOT NULL,
	plan_hash VARCHAR(64) NOT NULL,
	reviewed_plan JSONB NOT NULL,
	idempotency_key VARCHAR(128) NOT NULL,
	request_hash VARCHAR(64) NOT NULL,
	requested_at TIMESTAMP WITH TIME ZONE NOT NULL,
	not_before TIMESTAMP WITH TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_workspace_deletion_scope UNIQUE (workspace_id),
	CONSTRAINT uq_workspace_deletion_generation UNIQUE (generation),
	CONSTRAINT ck_workspace_deletion_stage CHECK (state IN
            ('FENCED','PURGING','COMPLETED','NEEDS_ATTENTION') AND phase IN
            ('AWAITING_OPERATOR','OBJECTS','CONTENT','VERIFY','COMPLETE') AND state_version>=1),
	CONSTRAINT ck_workspace_deletion_hash CHECK (plan_hash ~ '^[0-9a-f]{64}$' AND request_hash ~
            '^[0-9a-f]{64}$'),
	CONSTRAINT ck_workspace_deletion_plan CHECK (jsonb_typeof(reviewed_plan)='object' AND
            octet_length(reviewed_plan::text)<=16384),
	CONSTRAINT ck_workspace_deletion_deadline CHECK (not_before>=requested_at),
	FOREIGN KEY(owner_user_id) REFERENCES users (id) ON DELETE RESTRICT
)


    """)
    _projection_role()
    _lifecycle_functions()
    _workspace_and_job_policies()
    _content_fences()
    _plan_projection()
    _guards()


def _projection_role() -> None:
    # This declaration runs only when the separately approved migration runs.
    # No LOGIN credential or role membership is created for this helper.
    op.execute("""
        DO $$ BEGIN
            IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE
            rolname='conceptflowai_operations_authorizer')
            THEN CREATE ROLE conceptflowai_operations_authorizer NOLOGIN NOSUPERUSER
                NOBYPASSRLS NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION;
            END IF;
            IF EXISTS(SELECT 1 FROM pg_roles WHERE rolname='conceptflowai_operations_authorizer'
                AND (rolcanlogin OR rolsuper OR rolbypassrls OR rolcreatedb OR rolcreaterole)) OR
            EXISTS(SELECT 1 FROM pg_auth_members a
                    JOIN pg_roles r ON r.oid=a.member WHERE
            r.rolname='conceptflowai_operations_authorizer') THEN
                RAISE EXCEPTION 'Operations projection requires a restricted NOLOGIN role';
            END IF;
        END $$
    """)
    op.execute(f"GRANT USAGE ON SCHEMA public TO {HELPER}")
    op.execute(
        f"GRANT SELECT(id,owner_user_id,lifecycle_state,lifecycle_version) ON "
        f"workspaces TO {HELPER}"
    )
    op.execute(f"GRANT SELECT(id,active) ON users TO {HELPER}")
    op.execute(f"GRANT SELECT(workspace_id,user_id,role) ON memberships TO {HELPER}")
    for table in ("workspaces", "memberships"):
        op.execute(
            f"CREATE POLICY {table}_operations_projection ON {table} FOR SELECT TO "
            f"{HELPER} USING(true)"
        )
    for table in CONTENT:
        columns = _metadata_columns(table)
        op.execute(f"GRANT SELECT({','.join(sorted(columns))}) ON {table} TO {HELPER}")
        op.execute(
            f"CREATE POLICY {table}_operations_projection ON {table} FOR SELECT TO "
            f"{HELPER} USING(true)"
        )


def _lifecycle_functions() -> None:
    op.execute("""
        CREATE FUNCTION workspace_active(workspace uuid) RETURNS boolean
        LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
            SELECT EXISTS(SELECT 1 FROM public.workspaces w WHERE w.id=workspace
                AND w.lifecycle_state='ACTIVE')
        $$
    """)
    op.execute("""
        CREATE FUNCTION workspace_write_active(workspace uuid) RETURNS boolean
        LANGUAGE plpgsql VOLATILE SET search_path=pg_catalog AS $$
        DECLARE admitted boolean; BEGIN
            PERFORM pg_advisory_xact_lock_shared(hashtextextended(workspace::text,0));
            SELECT w.lifecycle_state='ACTIVE' INTO admitted FROM public.workspaces w WHERE
            w.id=workspace;
            RETURN COALESCE(admitted,false);
        END $$
    """)
    callers = ",".join(("conceptflowai_app", *WORKERS, "conceptflowai_delivery_authorizer"))
    for function in ("workspace_active(uuid)", "workspace_write_active(uuid)"):
        op.execute(f"REVOKE ALL ON FUNCTION {function} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {function} TO {callers}")
    for role in (*WORKERS, "conceptflowai_delivery_authorizer"):
        op.execute(f"GRANT SELECT(id,lifecycle_state,lifecycle_version) ON workspaces TO {role}")
        op.execute(
            f"CREATE POLICY workspaces_lifecycle_{role} ON workspaces FOR SELECT TO "
            f"{role} USING(true)"
        )


def _workspace_and_job_policies() -> None:
    op.execute("DROP POLICY workspaces_read ON workspaces")
    op.execute(
        "CREATE POLICY workspaces_read ON workspaces FOR SELECT TO conceptflowai_app USING("
        f"(NULLIF(current_setting('app.workspace_id',true),'') IS NULL OR "
        f"id=NULLIF(current_setting('app.workspace_id',true),'')::uuid) "
        f"AND (lifecycle_state='ACTIVE' OR owner_user_id={ACTOR}) "
        f"AND EXISTS(SELECT 1 FROM memberships m WHERE "
        f"m.workspace_id=workspaces.id AND m.user_id={ACTOR}))"
    )
    owner = (
        f"owner_user_id={ACTOR} AND EXISTS(SELECT 1 FROM users u WHERE u.id={ACTOR} AND u.active)"
    )
    op.execute(
        "CREATE POLICY workspaces_initial_lifecycle ON workspaces AS RESTRICTIVE "
        "FOR INSERT TO conceptflowai_app WITH CHECK(lifecycle_state='ACTIVE' AND "
        "lifecycle_version=1)"
    )
    op.execute("GRANT UPDATE(lifecycle_state,lifecycle_version) ON workspaces TO conceptflowai_app")
    op.execute(
        f"CREATE POLICY workspaces_owner_fence ON workspaces FOR UPDATE TO "
        f"conceptflowai_app USING({owner}) WITH "
        f"CHECK({owner} AND lifecycle_state='DELETING')"
    )
    op.execute("ALTER TABLE workspace_deletion_jobs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE workspace_deletion_jobs FORCE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON workspace_deletion_jobs FROM PUBLIC")
    op.execute("GRANT SELECT,INSERT ON workspace_deletion_jobs TO conceptflowai_app")
    op.execute(
        f"CREATE POLICY deletion_job_owner_read ON workspace_deletion_jobs FOR "
        f"SELECT TO conceptflowai_app USING({owner})"
    )
    op.execute(
        f"CREATE POLICY deletion_job_owner_request ON workspace_deletion_jobs FOR "
        f"INSERT TO conceptflowai_app WITH CHECK({owner} "
        "AND state='FENCED' AND phase='AWAITING_OPERATOR' AND state_version=1 "
        "AND policy_version='workspace-deletion-fence-v1' "
        "AND reviewed_plan->>'policy_version'=policy_version "
        "AND not_before>=requested_at+interval '300 seconds' "
        "AND "
        "not_before>=COALESCE((reviewed_plan->>'max_upload_capability_expires_at')::timestamptz,requested_at)"
        " "
        "AND "
        "not_before>=COALESCE((reviewed_plan->>'max_worker_deadline_at')::timestamptz,requested_at)"
        " "
        "AND EXISTS(SELECT 1 FROM workspaces w WHERE w.id=workspace_deletion_jobs.workspace_id "
        f"AND w.owner_user_id={ACTOR} AND w.lifecycle_state='ACTIVE' "
        "AND reviewed_plan->>'workspace_id'=w.id::text "
        "AND (reviewed_plan->>'lifecycle_version')::int=w.lifecycle_version "
        "AND reviewed_plan->>'lifecycle_state'='ACTIVE'))"
    )


def _policy(table: str, role: str, command: str, expression: str) -> None:
    name = f"lifecycle_{command.lower()}_{role.removeprefix('conceptflowai_')}"
    clause = "WITH CHECK" if command == "INSERT" else "USING"
    suffix = f" WITH CHECK({expression})" if command == "UPDATE" else ""
    op.execute(
        f"CREATE POLICY {name} ON {table} AS RESTRICTIVE FOR {command} TO {role} "
        f"{clause}({expression}){suffix}"
    )


def _content_fences() -> None:
    # Application content is inaccessible as soon as the fence commits. The
    # deletion metadata projection is separate and never grants payload SELECT.
    for table in CONTENT:
        _policy(table, "conceptflowai_app", "SELECT", "workspace_active(workspace_id)")
        for command in ("INSERT", "UPDATE", "DELETE"):
            _policy(table, "conceptflowai_app", command, "workspace_write_active(workspace_id)")
    metadata = {
        "conceptflowai_runtime_worker": {
            "runs",
            "run_steps",
            "step_attempts",
            "runtime_outbox",
            "run_events",
            "artifact_references",
            "runtime_workspace_capacity",
            "input_items",
            "run_input_assignments",
        },
        "conceptflowai_planning_worker": {
            "planning_jobs",
            "planning_attempts",
            "planning_budget_windows",
        },
        "conceptflowai_delivery_worker": {
            "delivery_effects",
            "delivery_attempts",
            "delivery_events",
            "delivery_approvals",
            "delivery_quota_windows",
            "delivery_workspace_quota_windows",
        },
        "conceptflowai_scheduler_worker": {
            "schedule_bindings",
            "schedule_occurrences",
            "input_collections",
            "runtime_workspace_capacity",
            "runs",
            "run_steps",
            "runtime_outbox",
            "run_events",
            "artifact_references",
            "run_input_assignments",
        },
        "conceptflowai_artifact_worker": set(),
        "conceptflowai_delivery_authorizer": {"delivery_effects", "delivery_recipient_bindings"},
    }
    role_tables = {
        "conceptflowai_runtime_worker": metadata["conceptflowai_runtime_worker"] | {"artifacts"},
        "conceptflowai_planning_worker": {
            "planning_jobs",
            "planning_attempts",
            "planning_payloads",
            "planning_budget_windows",
        },
        "conceptflowai_delivery_worker": {
            table for table in CONTENT if table.startswith("delivery_")
        },
        "conceptflowai_scheduler_worker": metadata["conceptflowai_scheduler_worker"]
        | {"input_items", "artifacts", "workflow_revisions"},
        "conceptflowai_artifact_worker": {"artifacts", "artifact_references"},
        "conceptflowai_delivery_authorizer": {
            "runs",
            "artifacts",
            "delivery_effects",
            "delivery_recipient_bindings",
        },
    }
    for role, ledger_tables in metadata.items():
        for table in sorted(role_tables[role]):
            if table not in ledger_tables:
                _policy(table, role, "SELECT", "workspace_active(workspace_id)")
            # New work is forbidden; ledger events and summarized skipped slots
            # can still record why a pending action was fenced.
            insert = "workspace_write_active(workspace_id)"
            if (role == "conceptflowai_runtime_worker" and table == "run_events") or (
                role == "conceptflowai_delivery_worker" and table == "delivery_events"
            ):
                insert = "true"
            elif role == "conceptflowai_scheduler_worker" and table == "schedule_occurrences":
                insert += " OR state='SKIPPED'"
            _policy(table, role, "INSERT", insert)
            update = "workspace_write_active(workspace_id)"
            if (
                table in ledger_tables
                and table
                not in {
                    "runtime_outbox",
                    "run_events",
                    "delivery_events",
                    "artifact_references",
                    "input_collections",
                }
                and role
                in {
                    "conceptflowai_runtime_worker",
                    "conceptflowai_planning_worker",
                    "conceptflowai_delivery_worker",
                    "conceptflowai_scheduler_worker",
                }
            ):
                # A trigger below limits fenced ledger writes to settlement,
                # cancellation and attention; no new lease/result may appear.
                update = "true"
            _policy(table, role, "UPDATE", update)
            deletion = "workspace_write_active(workspace_id)"
            if role == "conceptflowai_runtime_worker" and table == "artifact_references":
                deletion = "true"
            _policy(table, role, "DELETE", deletion)


def _plan_projection() -> None:
    counts = ",".join(
        f"'{table}',(SELECT count(*) FROM public.{table} WHERE workspace_id=scope)"
        for table in CONTENT
    )
    op.execute(f"""
        CREATE FUNCTION operations_workspace_plan(scope uuid) RETURNS jsonb
        LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$ BEGIN
            IF NOT EXISTS(SELECT 1 FROM public.workspaces w JOIN public.memberships m
                ON m.workspace_id=w.id AND m.user_id=w.owner_user_id
                JOIN public.users u ON u.id=m.user_id WHERE w.id=scope
                AND w.owner_user_id=NULLIF(current_setting('app.user_id',true),'')::uuid
                AND m.role='owner' AND u.active) THEN RETURN NULL; END IF;
            RETURN jsonb_build_object('record_counts',jsonb_build_object({counts}),
                'active_work',jsonb_build_object(
                    'runs',(SELECT count(*) FROM public.runs WHERE workspace_id=scope
                        AND state IN ('QUEUED','RUNNING','CANCEL_REQUESTED')),
                    'planning_jobs',(SELECT count(*) FROM public.planning_jobs
                        WHERE workspace_id=scope
                        AND state IN ('QUEUED','RUNNING')),
                    'delivery_effects',(SELECT count(*) FROM public.delivery_effects
                        WHERE workspace_id=scope
                        AND state IN ('AWAITING_APPROVAL','READY','DISPATCHING','INDETERMINATE')),
                    'artifact_scans',(SELECT count(*) FROM public.artifacts WHERE workspace_id=scope
                        AND state IN ('SCAN_PENDING','SCANNING')),
                    'schedules',(SELECT count(*) FROM public.schedule_bindings
                        WHERE workspace_id=scope AND state='ACTIVE'),
                    'reserved_inputs',(SELECT count(*) FROM public.input_items
                        WHERE workspace_id=scope AND state='RESERVED')),
                'artifact_pin_count',(SELECT count(*) FROM public.artifact_references
                    WHERE workspace_id=scope AND required_until>clock_timestamp()),
                'uncertain_effects',(SELECT count(*) FROM public.delivery_effects
                    WHERE workspace_id=scope AND state IN ('DISPATCHING','INDETERMINATE')),
                'max_upload_capability_expires_at',(SELECT max(upload_expires_at)
                    FROM public.artifacts
                    WHERE workspace_id=scope AND origin='UPLOAD'
                    AND upload_expires_at>clock_timestamp()),
                'max_worker_deadline_at',GREATEST(
                    (SELECT max(hard_deadline_at) FROM public.run_steps WHERE workspace_id=scope),
                    (SELECT max(hard_deadline_at) FROM public.planning_jobs
                        WHERE workspace_id=scope),
                    (SELECT max(hard_deadline_at) FROM public.delivery_effects
                        WHERE workspace_id=scope),
                    (SELECT max(lease_expires_at) FROM public.artifacts WHERE workspace_id=scope)));
        END $$
    """)
    op.execute(f"ALTER FUNCTION operations_workspace_plan(uuid) OWNER TO {HELPER}")
    op.execute("REVOKE ALL ON FUNCTION operations_workspace_plan(uuid) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION operations_workspace_plan(uuid) TO conceptflowai_app")


def _guards() -> None:
    op.execute("""
        CREATE FUNCTION workspace_lifecycle_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN
            IF (to_jsonb(NEW)-ARRAY['lifecycle_state','lifecycle_version']) IS DISTINCT FROM
                (to_jsonb(OLD)-ARRAY['lifecycle_state','lifecycle_version']) OR
                OLD.lifecycle_state<>'ACTIVE' OR NEW.lifecycle_state<>'DELETING'
                OR NEW.lifecycle_version<>OLD.lifecycle_version+1 OR NOT EXISTS(
                    SELECT 1 FROM public.workspace_deletion_jobs j WHERE j.workspace_id=OLD.id
                        AND j.owner_user_id=OLD.owner_user_id AND j.state='FENCED') THEN
                RAISE EXCEPTION 'Workspace lifecycle is monotonic and requires deletion intent'
                    USING ERRCODE='42501';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute(
        "CREATE TRIGGER workspace_lifecycle_guard BEFORE UPDATE ON workspaces FOR "
        "EACH ROW EXECUTE FUNCTION workspace_lifecycle_guard()"
    )
    op.execute("""
        CREATE FUNCTION workspace_deletion_job_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN
            IF (to_jsonb(NEW)-ARRAY['state','phase','state_version']) IS DISTINCT FROM
                (to_jsonb(OLD)-ARRAY['state','phase','state_version'])
                OR NEW.state_version<>OLD.state_version+1 OR OLD.state='COMPLETED'
                OR (NEW.state<>OLD.state AND NOT (
                    (OLD.state='FENCED' AND NEW.state IN ('PURGING','NEEDS_ATTENTION')) OR
                    (OLD.state='PURGING' AND NEW.state IN ('COMPLETED','NEEDS_ATTENTION')) OR
                    (OLD.state='NEEDS_ATTENTION' AND NEW.state='PURGING'))) THEN
                RAISE EXCEPTION 'Deletion job scope and generation are immutable' USING
            ERRCODE='42501';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute(
        "CREATE TRIGGER workspace_deletion_job_guard BEFORE UPDATE ON "
        "workspace_deletion_jobs FOR EACH ROW EXECUTE FUNCTION "
        "workspace_deletion_job_guard()"
    )
    op.execute("""
        CREATE FUNCTION workspace_deletion_intent_committed() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN
            IF NOT EXISTS(SELECT 1 FROM public.workspaces w WHERE w.id=NEW.workspace_id
                AND w.owner_user_id=NEW.owner_user_id AND w.lifecycle_state='DELETING') THEN
                RAISE EXCEPTION 'Deletion intent requires its atomic workspace fence' USING
            ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute(
        "CREATE CONSTRAINT TRIGGER workspace_deletion_intent_committed AFTER INSERT"
        " ON workspace_deletion_jobs DEFERRABLE INITIALLY DEFERRED FOR EACH ROW "
        "EXECUTE FUNCTION workspace_deletion_intent_committed()"
    )
    op.execute("""
        CREATE FUNCTION workspace_fenced_ledger_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$
        DECLARE allowed text[]; BEGIN
            PERFORM pg_advisory_xact_lock_shared(hashtextextended(NEW.workspace_id::text,0));
            IF public.workspace_active(NEW.workspace_id) THEN RETURN NEW; END IF;
            IF TG_TABLE_NAME='runs' THEN
                IF NEW.state=OLD.state AND (to_jsonb(NEW)-'last_reconciled_at')=
                    (to_jsonb(OLD)-'last_reconciled_at') THEN RETURN NEW; END IF;
                allowed=ARRAY['state','state_version','error_code','finished_at',
            'last_reconciled_at'];
                IF NEW.state NOT IN ('FAILED','CANCELLED','EXPIRED') OR
                    (to_jsonb(NEW)-allowed) IS DISTINCT FROM (to_jsonb(OLD)-allowed) THEN
                    RAISE EXCEPTION 'Fenced runs can only terminate' USING ERRCODE='42501';
                END IF;
            ELSIF TG_TABLE_NAME='run_steps' THEN
                allowed=ARRAY['state','error_code','finished_at','lease_token','lease_expires_at',
            'hard_deadline_at'];
                IF NEW.state NOT IN ('FAILED','CANCELLED') OR
                    (to_jsonb(NEW)-allowed) IS DISTINCT FROM (to_jsonb(OLD)-allowed) THEN
                    RAISE EXCEPTION 'Fenced steps can only terminate' USING ERRCODE='42501';
                END IF;
            ELSIF TG_TABLE_NAME='step_attempts' THEN
                allowed=ARRAY['state','error_code','finished_at'];
                IF NEW.state NOT IN ('FAILED','CANCELLED') OR
                    (to_jsonb(NEW)-allowed) IS DISTINCT FROM (to_jsonb(OLD)-allowed) THEN
                    RAISE EXCEPTION 'Fenced attempts cannot publish' USING ERRCODE='42501';
                END IF;
            ELSIF TG_TABLE_NAME='runtime_workspace_capacity' THEN
                IF NEW.active_runs>OLD.active_runs THEN
                    RAISE EXCEPTION 'Fenced capacity cannot increase' USING ERRCODE='42501'; END IF;
            ELSIF TG_TABLE_NAME='input_items' THEN
                IF NEW.state<>'NEEDS_ATTENTION' THEN
                    RAISE EXCEPTION 'Fenced inputs cannot consume or replay' USING
            ERRCODE='42501'; END IF;
            ELSIF TG_TABLE_NAME='run_input_assignments' THEN
                RAISE EXCEPTION 'Fenced input assignments cannot change' USING ERRCODE='42501';
            ELSIF TG_TABLE_NAME='planning_jobs' THEN
                allowed=ARRAY['state','state_version','error_code','lease_token','lease_expires_at',
                    'hard_deadline_at','finished_at','charged_tokens','charged_cost_microusd',
                    'reserved_tokens','reserved_cost_microusd','usage_anomaly'];
                IF (to_jsonb(NEW)-allowed) IS DISTINCT FROM (to_jsonb(OLD)-allowed)
                    OR (NEW.state IN ('QUEUED','RUNNING','SUCCEEDED') AND NEW.state<>OLD.state)
                    OR (NEW.lease_token IS NOT NULL AND NEW.lease_token IS DISTINCT FROM
            OLD.lease_token)
                    OR (NEW.lease_expires_at IS NOT NULL AND NEW.lease_expires_at IS DISTINCT FROM
            OLD.lease_expires_at)
                    OR (NEW.hard_deadline_at IS NOT NULL AND NEW.hard_deadline_at IS DISTINCT FROM
            OLD.hard_deadline_at) THEN
                    RAISE EXCEPTION 'Fenced planning permits settlement only' USING
            ERRCODE='42501'; END IF;
            ELSIF TG_TABLE_NAME='planning_attempts' THEN
                IF NEW.dispatched_at IS DISTINCT FROM OLD.dispatched_at
                    OR (NEW.state='SUCCEEDED' AND OLD.state<>'SUCCEEDED') THEN
                    RAISE EXCEPTION 'Fenced planning cannot dispatch or publish' USING
            ERRCODE='42501'; END IF;
            ELSIF TG_TABLE_NAME='planning_budget_windows' THEN
                IF NEW.reserved_tokens>OLD.reserved_tokens OR
            NEW.reserved_cost_microusd>OLD.reserved_cost_microusd THEN
                    RAISE EXCEPTION 'Fenced planning cannot reserve budget' USING ERRCODE='42501';
            END IF;
            ELSIF TG_TABLE_NAME='delivery_effects' THEN
                allowed=ARRAY['state','state_version','error_code','finished_at','lease_token',
                    'lease_expires_at','hard_deadline_at','quota_reserved','cancel_requested',
            'reconcile_requested'];
                IF (to_jsonb(NEW)-allowed) IS DISTINCT FROM (to_jsonb(OLD)-allowed)
                    OR NEW.state NOT IN ('ACCEPTED','NOT_ACCEPTED','INDETERMINATE','CANCELLED')
                    OR (NEW.lease_token IS NOT NULL AND NEW.lease_token IS DISTINCT FROM
            OLD.lease_token)
                    OR (NEW.lease_expires_at IS NOT NULL AND NEW.lease_expires_at IS DISTINCT FROM
            OLD.lease_expires_at)
                    OR (NEW.hard_deadline_at IS NOT NULL AND NEW.hard_deadline_at IS DISTINCT FROM
            OLD.hard_deadline_at) THEN
                    RAISE EXCEPTION
            'Fenced delivery permits receipts and terminal settlement only' USING ERRCODE='42501';
            END IF;
            ELSIF TG_TABLE_NAME='delivery_attempts' THEN
                IF NEW.dispatch_started_at IS DISTINCT FROM OLD.dispatch_started_at THEN
                    RAISE EXCEPTION 'Fenced delivery cannot dispatch' USING ERRCODE='42501'; END IF;
            ELSIF TG_TABLE_NAME='delivery_approvals' THEN
                IF NEW.state NOT IN ('EXPIRED','CANCELLED','DENIED') THEN
                    RAISE EXCEPTION 'Fenced approval cannot grant authority' USING
            ERRCODE='42501'; END IF;
            ELSIF TG_TABLE_NAME IN ('delivery_quota_windows','delivery_workspace_quota_windows')
            THEN
                IF NEW.reserved>OLD.reserved THEN
                    RAISE EXCEPTION 'Fenced delivery cannot reserve quota' USING ERRCODE='42501';
            END IF;
            ELSIF TG_TABLE_NAME='schedule_bindings' THEN
                IF NEW.state NOT IN ('PAUSED','NEEDS_ATTENTION') THEN
                    RAISE EXCEPTION 'Fenced schedules cannot activate or advance' USING
            ERRCODE='42501'; END IF;
            ELSIF TG_TABLE_NAME='schedule_occurrences' THEN
                IF NEW.state<>'SKIPPED' OR NEW.run_id IS NOT NULL THEN
                    RAISE EXCEPTION 'Fenced occurrence cannot admit work' USING ERRCODE='42501';
            END IF;
            ELSE
                RAISE EXCEPTION 'Workspace is fenced' USING ERRCODE='42501';
            END IF;
            RETURN NEW;
        END $$
    """)
    for table in (
        "runs",
        "run_steps",
        "step_attempts",
        "runtime_workspace_capacity",
        "input_items",
        "run_input_assignments",
        "planning_jobs",
        "planning_attempts",
        "planning_budget_windows",
        "delivery_effects",
        "delivery_attempts",
        "delivery_approvals",
        "delivery_quota_windows",
        "delivery_workspace_quota_windows",
        "schedule_bindings",
        "schedule_occurrences",
    ):
        op.execute(
            f"CREATE TRIGGER workspace_fenced_ledger_guard BEFORE UPDATE ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION workspace_fenced_ledger_guard()"
        )
    for name in (
        "workspace_lifecycle_guard",
        "workspace_deletion_job_guard",
        "workspace_deletion_intent_committed",
        "workspace_fenced_ledger_guard",
    ):
        op.execute(f"REVOKE ALL ON FUNCTION {name}() FROM PUBLIC")


def downgrade() -> None:
    op.execute("LOCK TABLE workspaces,workspace_deletion_jobs IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN IF EXISTS(SELECT 1 FROM workspace_deletion_jobs) OR
            EXISTS(SELECT 1 FROM workspaces WHERE lifecycle_state<>'ACTIVE') THEN
            RAISE EXCEPTION 'Cannot downgrade retained deletion intent or undo a workspace fence'
                USING ERRCODE='23514'; END IF; END $$
    """)
    for table in CONTENT:
        for role in ("conceptflowai_app", *WORKERS, "conceptflowai_delivery_authorizer"):
            for command in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                name = f"lifecycle_{command.lower()}_{role.removeprefix('conceptflowai_')}"
                op.execute(f"DROP POLICY IF EXISTS {name} ON {table}")
        op.execute(f"DROP POLICY {table}_operations_projection ON {table}")
        op.execute(
            f"REVOKE SELECT({','.join(sorted(_metadata_columns(table)))}) ON {table} FROM {HELPER}"
        )
    for table in (
        "runs",
        "run_steps",
        "step_attempts",
        "runtime_workspace_capacity",
        "input_items",
        "run_input_assignments",
        "planning_jobs",
        "planning_attempts",
        "planning_budget_windows",
        "delivery_effects",
        "delivery_attempts",
        "delivery_approvals",
        "delivery_quota_windows",
        "delivery_workspace_quota_windows",
        "schedule_bindings",
        "schedule_occurrences",
    ):
        op.execute(f"DROP TRIGGER workspace_fenced_ledger_guard ON {table}")
    op.execute("DROP TRIGGER workspace_lifecycle_guard ON workspaces")
    op.execute("DROP TABLE workspace_deletion_jobs")
    for name in (
        "workspace_lifecycle_guard",
        "workspace_deletion_job_guard",
        "workspace_deletion_intent_committed",
        "workspace_fenced_ledger_guard",
    ):
        op.execute(f"DROP FUNCTION {name}()")
    op.execute("DROP FUNCTION operations_workspace_plan(uuid)")
    op.execute("DROP FUNCTION workspace_write_active(uuid)")
    op.execute("DROP FUNCTION workspace_active(uuid)")
    op.execute("DROP POLICY workspaces_owner_fence ON workspaces")
    op.execute("DROP POLICY workspaces_initial_lifecycle ON workspaces")
    op.execute("DROP POLICY workspaces_read ON workspaces")
    op.execute(
        "CREATE POLICY workspaces_read ON workspaces FOR SELECT TO conceptflowai_app USING("
        "(NULLIF(current_setting('app.workspace_id',true),'') IS NULL OR "
        "id=NULLIF(current_setting('app.workspace_id',true),'')::uuid) AND EXISTS(SELECT 1 FROM "
        f"memberships m WHERE m.workspace_id=workspaces.id AND m.user_id={ACTOR}))"
    )
    for role in (*WORKERS, "conceptflowai_delivery_authorizer"):
        op.execute(f"DROP POLICY workspaces_lifecycle_{role} ON workspaces")
        op.execute(f"REVOKE SELECT(id,lifecycle_state,lifecycle_version) ON workspaces FROM {role}")
    for table in ("workspaces", "memberships"):
        op.execute(f"DROP POLICY {table}_operations_projection ON {table}")
    op.execute(
        f"REVOKE SELECT(id,owner_user_id,lifecycle_state,lifecycle_version) ON "
        f"workspaces FROM {HELPER}"
    )
    op.execute(f"REVOKE SELECT(id,active) ON users FROM {HELPER}")
    op.execute(f"REVOKE SELECT(workspace_id,user_id,role) ON memberships FROM {HELPER}")
    op.execute(
        "REVOKE UPDATE(lifecycle_state,lifecycle_version) ON workspaces FROM conceptflowai_app"
    )
    op.drop_constraint("ck_workspaces_lifecycle", "workspaces", type_="check")
    op.drop_column("workspaces", "lifecycle_version")
    op.drop_column("workspaces", "lifecycle_state")


def _metadata_columns(table: str) -> set[str]:
    return {
        "workspace_id",
        *{
            "artifacts": {"origin", "upload_expires_at", "lease_expires_at", "state"},
            "runs": {"state"},
            "run_steps": {"hard_deadline_at"},
            "planning_jobs": {"state", "hard_deadline_at"},
            "delivery_effects": {"state", "hard_deadline_at"},
            "schedule_bindings": {"state"},
            "input_items": {"state"},
            "artifact_references": {"required_until"},
        }.get(table, set()),
    }
