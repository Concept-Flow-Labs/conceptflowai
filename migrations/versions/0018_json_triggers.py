"""Owned JSON webhook/timer authority with bounded durable run admission.

Revision ID: 0018_json_triggers
Revises: 0017_workflow_lifecycle
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0018_json_triggers"
down_revision: str | None = "0017_workflow_lifecycle"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP = "conceptflowai_app"
WORKER = "conceptflowai_scheduler_worker"
HELPER = "conceptflowai_scheduler_authorizer"
ARCHIVER = "conceptflowai_operations_authorizer"
PURGER = "conceptflowai_purge_authorizer"
ACTOR = "NULLIF(current_setting('app.user_id',true),'')::uuid"
SCOPE = "NULLIF(current_setting('app.workspace_id',true),'')::uuid"
MUTABLE = "state,state_version,next_due_at,authorized_at,error_code,updated_at"
COMMAND_MUTABLE = "state,result,error_code,run_id"
SNAPSHOTS = (
    ("workflow_active", "uuid,uuid"),
    ("operations_workspace_plan", "uuid"),
    ("operations_purge_plan", "uuid,uuid"),
    ("operations_purge_delete_content", "uuid,uuid"),
    ("operations_purge_complete", "uuid,uuid"),
)


def _owner(alias: str, *, edit: bool = False) -> str:
    role = " AND m.role IN ('owner','admin','builder')" if edit else ""
    return (
        f"{alias}.owner_user_id={ACTOR} AND ({SCOPE} IS NULL OR "
        f"{alias}.workspace_id={SCOPE}) AND workspace_active({alias}.workspace_id) "
        "AND EXISTS(SELECT 1 FROM public.memberships m JOIN public.users u ON u.id=m.user_id "
        f"WHERE m.workspace_id={alias}.workspace_id AND m.user_id={ACTOR} AND u.active{role})"
    )


def _timer_authority(alias: str) -> str:
    return (
        f"{alias}.kind='timer' AND {alias}.state='ACTIVE' "
        f"AND public.workflow_active({alias}.workflow_id,{alias}.workspace_id) "
        "AND EXISTS(SELECT 1 FROM public.memberships m JOIN public.users u ON u.id=m.user_id "
        f"WHERE m.workspace_id={alias}.workspace_id AND m.user_id={alias}.owner_user_id "
        "AND u.active AND m.role IN ('owner','admin','builder'))"
    )


def _install(signature: str, body: str, owner: str = HELPER) -> None:
    op.execute(body)
    op.execute(f"ALTER FUNCTION {signature} OWNER TO {owner}")
    op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")


def _save_function(name: str, arguments: str) -> None:
    snapshot = name + "_before_json_triggers"
    op.execute(f"""
        DO $migration$ DECLARE original text; principal text; BEGIN
            original=pg_get_functiondef('public.{name}({arguments})'::regprocedure);
            SELECT pg_get_userbyid(proowner) INTO principal FROM pg_proc
                WHERE oid='public.{name}({arguments})'::regprocedure;
            EXECUTE replace(original,'FUNCTION public.{name}(',
                'FUNCTION public.{snapshot}(');
            EXECUTE format('ALTER FUNCTION public.{snapshot}({arguments}) OWNER TO %I',principal);
            REVOKE ALL ON FUNCTION public.{snapshot}({arguments}) FROM PUBLIC;
        END $migration$
    """)


def upgrade() -> None:
    _roles()
    _tables()
    for name, arguments in SNAPSHOTS:
        _save_function(name, arguments)
    _permissions()
    _workflow_active()
    _webhook_identity()
    _guards()
    _retirement()
    _runtime_policies()
    _archive()
    _purge()
    _readiness(revision)


def _roles() -> None:
    op.execute(f"""
        DO $$ BEGIN
            IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='{WORKER}' AND rolcanlogin
                AND NOT (rolsuper OR rolbypassrls OR rolinherit OR rolcreatedb OR rolcreaterole
                    OR rolreplication)) OR EXISTS(SELECT 1 FROM pg_roles
                WHERE rolname IN ('{HELPER}','{ARCHIVER}','{PURGER}') AND
                    (rolcanlogin OR rolsuper OR rolbypassrls OR rolinherit OR rolcreatedb
                        OR rolcreaterole OR rolreplication)) OR
                (SELECT count(*) FROM pg_roles WHERE
                    rolname IN ('{HELPER}','{ARCHIVER}','{PURGER}'))<>3 OR EXISTS(
                    SELECT 1 FROM pg_auth_members a JOIN pg_roles r
                        ON r.oid=a.member OR r.oid=a.roleid WHERE
                        r.rolname IN ('{WORKER}','{HELPER}','{ARCHIVER}','{PURGER}')) THEN
                RAISE EXCEPTION 'JSON triggers require the existing restricted local roles';
            END IF;
        END $$
    """)


def _tables() -> None:
    op.create_table(
        "json_triggers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("owner_user_id", sa.Uuid(), nullable=False),
        sa.Column("workflow_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        *(
            sa.Column(name, sa.String(64), nullable=False)
            for name in ("definition_hash", "execution_hash", "input_schema_hash", "scope_hash")
        ),
        sa.Column("inputs", postgresql.JSONB(), nullable=False),
        sa.Column("recurrence", postgresql.JSONB()),
        sa.Column("token_hash", sa.String(64)),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("state_version", sa.Integer(), nullable=False),
        sa.Column("next_due_at", sa.DateTime(timezone=True)),
        sa.Column("authorized_at", sa.DateTime(timezone=True)),
        sa.Column("error_code", sa.String(64)),
        *(
            sa.Column(name, sa.Integer(), nullable=False)
            for name in (
                "run_timeout_seconds",
                "max_active_runs",
                "max_artifact_bytes",
                "misfire_grace_seconds",
            )
        ),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(
            ["workspace_id", "workflow_id", "revision"],
            [
                "workflow_revisions.workspace_id",
                "workflow_revisions.workflow_id",
                "workflow_revisions.revision",
            ],
            name="fk_json_triggers_revision",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("workspace_id", "owner_user_id", "id", name="uq_json_triggers_owner"),
        sa.UniqueConstraint(
            "workflow_id", "owner_user_id", "idempotency_key", name="uq_json_triggers_create"
        ),
        sa.CheckConstraint(
            "kind IN ('webhook','timer') AND state IN "
            "('DRAFT','ACTIVE','PAUSED','REVOKED','NEEDS_ATTENTION') AND state_version>0",
            name="ck_json_triggers_state",
        ),
        sa.CheckConstraint(
            "definition_hash ~ '^[0-9a-f]{64}$' AND execution_hash ~ '^[0-9a-f]{64}$' AND "
            "input_schema_hash ~ '^[0-9a-f]{64}$' AND scope_hash ~ '^[0-9a-f]{64}$' AND "
            "request_hash ~ '^[0-9a-f]{64}$' AND length(idempotency_key) BETWEEN 1 AND 128",
            name="ck_json_triggers_hashes",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(inputs)='object' AND octet_length(inputs::text)<=262144 AND "
            "((kind='webhook' AND token_hash IS NOT NULL AND "
            "token_hash ~ '^[0-9a-f]{64}$' AND recurrence IS NULL "
            "AND inputs='{}'::jsonb) OR (kind='timer' AND token_hash IS NULL AND "
            "recurrence IS NOT NULL AND jsonb_typeof(recurrence)='object' "
            "AND octet_length(recurrence::text)<=4096))",
            name="ck_json_triggers_kind",
        ),
        sa.CheckConstraint(
            "(state='ACTIVE' AND authorized_at IS NOT NULL AND "
            "((kind='timer' AND next_due_at IS NOT NULL) OR "
            "(kind='webhook' AND next_due_at IS NULL))) OR "
            "(state<>'ACTIVE' AND next_due_at IS NULL AND authorized_at IS NULL)",
            name="ck_json_triggers_authority",
        ),
        sa.CheckConstraint(
            "run_timeout_seconds BETWEEN 1 AND 1800 AND max_active_runs BETWEEN 1 AND 10 "
            "AND max_artifact_bytes BETWEEN 1 AND 104857600 "
            "AND misfire_grace_seconds BETWEEN 0 AND 900",
            name="ck_json_triggers_limits",
        ),
    )
    op.create_index("ix_json_triggers_due", "json_triggers", ["state", "kind", "next_due_at", "id"])
    op.create_table(
        "json_trigger_commands",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("owner_user_id", sa.Uuid(), nullable=False),
        sa.Column("trigger_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("trigger_version", sa.Integer(), nullable=False),
        sa.Column("scope_hash", sa.String(64), nullable=False),
        sa.Column("scheduled_for", sa.DateTime(timezone=True)),
        sa.Column("run_id", sa.Uuid()),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column(
            "result", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column("error_code", sa.String(64)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "owner_user_id", "trigger_id"],
            ["json_triggers.workspace_id", "json_triggers.owner_user_id", "json_triggers.id"],
            name="fk_json_trigger_commands_owner",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "run_id"],
            ["runs.workspace_id", "runs.id"],
            name="fk_json_trigger_commands_run",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.UniqueConstraint("trigger_id", "idempotency_key", name="uq_json_trigger_commands_key"),
        sa.UniqueConstraint("trigger_id", "scheduled_for", name="uq_json_trigger_commands_slot"),
        sa.CheckConstraint(
            "kind IN ('activate','pause','revoke','webhook','timer') AND "
            "state IN ('APPLIED','ADMITTING','ADMITTED','SKIPPED') AND trigger_version>0 "
            "AND request_hash ~ '^[0-9a-f]{64}$' AND scope_hash ~ '^[0-9a-f]{64}$' "
            "AND length(idempotency_key) BETWEEN 1 AND 128",
            name="ck_json_trigger_commands_scope",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(result)='object' AND octet_length(result::text)<=16384",
            name="ck_json_trigger_commands_result",
        ),
    )


def _permissions() -> None:
    for table in ("json_triggers", "json_trigger_commands"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON {table} FROM PUBLIC")
        op.execute(f"GRANT SELECT,INSERT ON {table} TO {APP}")
        op.execute(
            f"CREATE POLICY {table}_owner_read ON {table} FOR SELECT TO {APP} "
            f"USING({_owner(table)})"
        )
        op.execute(
            f"CREATE POLICY {table}_owner_create ON {table} FOR INSERT TO {APP} "
            f"WITH CHECK({_owner(table, edit=True)} AND "
            f"workspace_write_active({table}.workspace_id))"
        )
        columns = MUTABLE if table == "json_triggers" else COMMAND_MUTABLE
        op.execute(f"GRANT UPDATE({columns}) ON {table} TO {APP}")
        op.execute(
            f"CREATE POLICY {table}_owner_update ON {table} FOR UPDATE TO {APP} "
            f"USING({_owner(table, edit=True)}) WITH CHECK({_owner(table, edit=True)} "
            f"AND workspace_write_active({table}.workspace_id))"
        )
    # Retirement uses an execute-only metadata capability below. Direct worker
    # updates never require visibility of a new inactive payload row.
    op.execute(
        f"GRANT SELECT,UPDATE(next_due_at,error_code,updated_at) ON json_triggers TO {WORKER}"
    )
    op.execute(
        f"CREATE POLICY json_triggers_worker_read ON json_triggers FOR SELECT TO {WORKER} "
        "USING(kind='timer' AND state='ACTIVE')"
    )
    op.execute(
        f"CREATE POLICY json_triggers_worker_update ON json_triggers FOR UPDATE TO {WORKER} "
        "USING(kind='timer' AND state='ACTIVE') WITH CHECK(kind='timer' AND "
        "state='ACTIVE' AND workspace_write_active(workspace_id) AND "
        f"{_timer_authority('json_triggers')})"
    )
    op.execute(
        f"GRANT SELECT,INSERT,UPDATE({COMMAND_MUTABLE}) ON json_trigger_commands TO {WORKER}"
    )
    scope = (
        "EXISTS(SELECT 1 FROM public.json_triggers t WHERE t.id=json_trigger_commands.trigger_id "
        "AND t.workspace_id=json_trigger_commands.workspace_id "
        "AND t.owner_user_id=json_trigger_commands.owner_user_id AND t.kind='timer' "
        "AND t.state='ACTIVE' AND json_trigger_commands.kind='timer')"
    )
    op.execute(
        f"CREATE POLICY json_trigger_commands_worker_read ON json_trigger_commands "
        f"FOR SELECT TO {WORKER} USING({scope})"
    )
    proof = (
        scope + " AND EXISTS(SELECT 1 FROM public.json_triggers t WHERE "
        "t.id=json_trigger_commands.trigger_id AND "
        "json_trigger_commands.scope_hash=t.scope_hash AND "
        "json_trigger_commands.trigger_version=t.state_version)"
    )
    op.execute(
        f"CREATE POLICY json_trigger_commands_worker_create ON json_trigger_commands "
        f"FOR INSERT TO {WORKER} WITH CHECK({proof})"
    )
    op.execute(
        f"CREATE POLICY json_trigger_commands_worker_update ON json_trigger_commands "
        f"FOR UPDATE TO {WORKER} USING({scope}) WITH CHECK({proof})"
    )
    # Only these NOLOGIN functions can perform a cross-owner identity lookup.
    op.execute(
        f"GRANT SELECT(id,workspace_id,owner_user_id,workflow_id,kind,state,token_hash) "
        f"ON json_triggers TO {HELPER}"
    )
    op.execute(
        f"CREATE POLICY json_triggers_identity_projection ON json_triggers FOR SELECT "
        f"TO {HELPER} USING(true)"
    )
    op.execute(
        f"GRANT SELECT(id,workspace_id,owner_user_id,workflow_id,kind,state,state_version),"
        f"UPDATE({MUTABLE}) ON json_triggers TO {ARCHIVER}"
    )
    op.execute(
        f"CREATE POLICY json_triggers_archive_projection ON json_triggers FOR SELECT "
        f"TO {ARCHIVER} USING(true)"
    )
    op.execute(
        f"CREATE POLICY json_triggers_archive_update ON json_triggers FOR UPDATE "
        f"TO {ARCHIVER} USING(true) WITH CHECK(true)"
    )


def _workflow_active() -> None:
    _install(
        "workflow_active(uuid,uuid)",
        f"""
        CREATE OR REPLACE FUNCTION workflow_active(workflow uuid,workspace uuid) RETURNS boolean
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE caller text; declared uuid; BEGIN
            IF public.workflow_active_before_json_triggers(workflow,workspace) THEN
                RETURN true; END IF;
            caller=COALESCE(NULLIF(current_setting('role',true),'none'),session_user::text);
            declared={SCOPE};
            IF caller<>'{WORKER}' OR workflow IS NULL OR workspace IS NULL OR
                (declared IS NOT NULL AND declared<>workspace) THEN RETURN false; END IF;
            IF NOT EXISTS(SELECT 1 FROM public.json_triggers t
                JOIN public.memberships m ON m.workspace_id=t.workspace_id
                    AND m.user_id=t.owner_user_id JOIN public.users u ON u.id=m.user_id
                WHERE t.workspace_id=workspace AND t.workflow_id=workflow AND t.kind='timer'
                    AND t.state='ACTIVE' AND u.active AND m.role IN ('owner','admin','builder'))
                THEN RETURN false; END IF;
            PERFORM pg_advisory_xact_lock_shared(hashtextextended(workspace::text,0));
            RETURN EXISTS(SELECT 1 FROM public.workflows w JOIN public.workspaces s
                ON s.id=w.workspace_id JOIN public.json_triggers t ON t.workflow_id=w.id
                    AND t.workspace_id=w.workspace_id JOIN public.memberships m
                    ON m.workspace_id=t.workspace_id AND m.user_id=t.owner_user_id
                JOIN public.users u ON u.id=m.user_id WHERE w.id=workflow
                    AND w.workspace_id=workspace AND w.lifecycle_state='ACTIVE'
                    AND s.lifecycle_state='ACTIVE' AND t.kind='timer' AND t.state='ACTIVE'
                    AND u.active AND m.role IN ('owner','admin','builder'));
        END $$
        """,
        ARCHIVER,
    )
    op.execute(f"GRANT EXECUTE ON FUNCTION workflow_active(uuid,uuid) TO {APP},{WORKER}")


def _webhook_identity() -> None:
    op.execute(f"GRANT SELECT(id,workspace_id,lifecycle_state) ON workflows TO {HELPER}")
    op.execute(f"GRANT SELECT(id,lifecycle_state) ON workspaces TO {HELPER}")
    op.execute(
        f"CREATE POLICY workflows_json_identity ON workflows FOR SELECT TO {HELPER} USING(true)"
    )
    op.execute(
        f"CREATE POLICY workspaces_json_identity ON workspaces FOR SELECT TO {HELPER} USING(true)"
    )
    _install(
        "json_trigger_webhook_identity(uuid,text)",
        f"""
        CREATE FUNCTION json_trigger_webhook_identity(trigger_id uuid,provided_hash text)
            RETURNS TABLE(workspace_id uuid,owner_user_id uuid)
        LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path=pg_catalog AS $$
            SELECT t.workspace_id,t.owner_user_id FROM public.json_triggers t
            JOIN public.memberships m ON m.workspace_id=t.workspace_id
                AND m.user_id=t.owner_user_id JOIN public.users u ON u.id=m.user_id
            JOIN public.workflows w ON w.id=t.workflow_id AND w.workspace_id=t.workspace_id
            JOIN public.workspaces s ON s.id=t.workspace_id
            WHERE session_user='{APP}' AND trigger_id IS NOT NULL
                AND provided_hash ~ '^[0-9a-f]{{64}}$' AND t.id=trigger_id
                AND t.token_hash=provided_hash AND t.kind='webhook' AND t.state='ACTIVE'
                AND u.active AND m.role IN ('owner','admin','builder')
                AND w.lifecycle_state='ACTIVE' AND s.lifecycle_state='ACTIVE'
        $$
        """,
    )
    op.execute(f"GRANT EXECUTE ON FUNCTION json_trigger_webhook_identity(uuid,text) TO {APP}")


def _guards() -> None:
    op.execute(f"""
        CREATE FUNCTION json_trigger_snapshot_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN
            IF TG_OP='INSERT' THEN
                IF NEW.state<>'DRAFT' OR NEW.state_version<>1 OR
                    NEW.next_due_at IS NOT NULL OR NEW.authorized_at IS NOT NULL THEN
                    RAISE EXCEPTION 'JSON_TRIGGER_INITIAL_STATE' USING ERRCODE='42501'; END IF;
            ELSE
                IF (to_jsonb(NEW)-ARRAY['state','state_version','next_due_at','authorized_at',
                    'error_code','updated_at']) IS DISTINCT FROM
                    (to_jsonb(OLD)-ARRAY['state','state_version','next_due_at','authorized_at',
                    'error_code','updated_at']) OR OLD.state='REVOKED' OR
                    NEW.state_version<OLD.state_version OR
                    NEW.state_version::bigint>OLD.state_version::bigint+1 THEN
                    RAISE EXCEPTION 'JSON_TRIGGER_SCOPE_IMMUTABLE' USING ERRCODE='42501'; END IF;
                IF current_user='{WORKER}' THEN
                    IF OLD.kind<>'timer' OR OLD.state<>'ACTIVE' OR
                        NEW.state<>'ACTIVE' OR ROW(NEW.state_version,NEW.authorized_at)
                            IS DISTINCT FROM ROW(OLD.state_version,OLD.authorized_at) THEN
                        RAISE EXCEPTION 'JSON_TRIGGER_WORKER_SCOPE' USING ERRCODE='42501'; END IF;
                ELSIF NEW.state_version::bigint<>OLD.state_version::bigint+1 THEN
                    RAISE EXCEPTION 'JSON_TRIGGER_VERSION' USING ERRCODE='42501';
                END IF;
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute("REVOKE ALL ON FUNCTION json_trigger_snapshot_guard() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER json_trigger_snapshot_guard BEFORE INSERT OR UPDATE ON "
        "json_triggers FOR EACH ROW EXECUTE FUNCTION json_trigger_snapshot_guard()"
    )
    op.execute("""
        CREATE FUNCTION json_trigger_command_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN
            IF NEW.result-ARRAY['state','state_version','next_due_at','authorized_at',
                'error_code','updated_at']<>'{}'::jsonb THEN
                RAISE EXCEPTION 'JSON_TRIGGER_RESULT_INVALID' USING ERRCODE='42501'; END IF;
            IF NEW.kind IN ('activate','pause','revoke') THEN
                IF NEW.state<>'APPLIED' OR NEW.run_id IS NOT NULL OR
                    NEW.scheduled_for IS NOT NULL OR TG_OP<>'INSERT' THEN
                    RAISE EXCEPTION 'JSON_TRIGGER_COMMAND_IMMUTABLE' USING ERRCODE='42501'; END IF;
            ELSE
                IF NOT EXISTS(SELECT 1 FROM public.json_triggers t WHERE t.id=NEW.trigger_id
                    AND t.workspace_id=NEW.workspace_id AND t.owner_user_id=NEW.owner_user_id
                    AND t.kind=NEW.kind) THEN
                    RAISE EXCEPTION 'JSON_TRIGGER_COMMAND_SCOPE' USING ERRCODE='42501'; END IF;
                IF NEW.result<>'{}'::jsonb OR (NEW.kind='timer')<>(NEW.scheduled_for IS NOT NULL)
                    OR (NEW.state IN ('ADMITTING','ADMITTED'))<>(NEW.run_id IS NOT NULL)
                    OR NEW.state NOT IN ('ADMITTING','ADMITTED','SKIPPED') THEN
                    RAISE EXCEPTION 'JSON_TRIGGER_ADMISSION_INVALID' USING ERRCODE='42501'; END IF;
                IF TG_OP='INSERT' AND NEW.state NOT IN ('ADMITTING','SKIPPED') THEN
                    RAISE EXCEPTION 'JSON_TRIGGER_ADMISSION_INITIAL' USING ERRCODE='42501'; END IF;
                IF TG_OP='UPDATE' AND (OLD.state<>'ADMITTING' OR
                    NEW.state NOT IN ('ADMITTED','SKIPPED') OR
                    (NEW.state='ADMITTED' AND NEW.run_id IS DISTINCT FROM OLD.run_id) OR
                    (to_jsonb(NEW)-ARRAY['state','result','error_code','run_id']) IS DISTINCT FROM
                    (to_jsonb(OLD)-ARRAY['state','result','error_code','run_id'])) THEN
                    RAISE EXCEPTION 'JSON_TRIGGER_COMMAND_IMMUTABLE' USING ERRCODE='42501'; END IF;
                IF NEW.state='ADMITTED' AND NOT EXISTS(SELECT 1 FROM public.runs r
                    JOIN public.json_triggers t ON t.id=NEW.trigger_id
                        AND t.workspace_id=NEW.workspace_id AND t.owner_user_id=NEW.owner_user_id
                    JOIN public.workflow_revisions v ON v.workspace_id=t.workspace_id
                        AND v.workflow_id=t.workflow_id AND v.revision=t.revision
                    WHERE r.id=NEW.run_id AND r.workspace_id=NEW.workspace_id
                        AND r.initiator_user_id=NEW.owner_user_id AND r.workflow_id=t.workflow_id
                        AND r.revision=t.revision AND r.definition_hash=t.definition_hash
                        AND r.execution_hash=t.execution_hash AND r.definition=v.definition
                        AND r.pinned_dependencies=v.pinned_dependencies AND r.max_attempts=1
                        AND r.request_hash=NEW.request_hash AND
                        r.idempotency_key='json-trigger:'||replace(NEW.id::text,'-','')) THEN
                    RAISE EXCEPTION 'JSON_TRIGGER_RUN_MISMATCH' USING ERRCODE='42501'; END IF;
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute("REVOKE ALL ON FUNCTION json_trigger_command_guard() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER json_trigger_command_guard BEFORE INSERT OR UPDATE ON "
        "json_trigger_commands FOR EACH ROW EXECUTE FUNCTION json_trigger_command_guard()"
    )


def _retirement() -> None:
    op.execute(f"GRANT SELECT(scope_hash) ON json_triggers TO {ARCHIVER}")
    op.execute(
        "GRANT SELECT(id,workspace_id,owner_user_id,trigger_id,kind,state,run_id,"
        f"trigger_version,scope_hash,error_code) ON json_trigger_commands TO {ARCHIVER}"
    )
    op.execute(
        "CREATE POLICY json_trigger_commands_retirement_projection ON json_trigger_commands "
        f"FOR SELECT TO {ARCHIVER} USING(true)"
    )
    _install(
        "json_trigger_retire(uuid,integer,uuid)",
        f"""
        CREATE FUNCTION json_trigger_retire(trigger_id uuid,expected_version integer,
            receipt_id uuid)
            RETURNS boolean
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE workspace uuid; current_row record; evidence record; BEGIN
            IF session_user<>'{WORKER}' OR
                COALESCE(NULLIF(current_setting('role',true),'none'),session_user::text)<>'{WORKER}'
                OR trigger_id IS NULL OR receipt_id IS NULL OR expected_version IS NULL
                OR expected_version<1 OR expected_version>=2147483647 THEN RETURN false; END IF;
            SELECT t.workspace_id INTO workspace FROM public.json_triggers t
                WHERE t.id=trigger_id AND t.kind='timer' AND t.state='ACTIVE'
                    AND t.state_version=expected_version;
            IF NOT FOUND THEN RETURN false; END IF;
            PERFORM pg_advisory_xact_lock(hashtextextended(workspace::text,0));
            SELECT t.id,t.workspace_id,t.owner_user_id,t.kind,t.state,t.state_version,t.scope_hash
                INTO current_row FROM public.json_triggers t WHERE t.id=trigger_id
                    AND t.workspace_id=workspace AND t.kind='timer' AND t.state='ACTIVE'
                    AND t.state_version=expected_version FOR UPDATE;
            IF NOT FOUND THEN RETURN false; END IF;
            SELECT c.error_code INTO evidence FROM public.json_trigger_commands c
                WHERE c.id=receipt_id AND c.trigger_id=current_row.id
                    AND c.workspace_id=current_row.workspace_id
                    AND c.owner_user_id=current_row.owner_user_id AND c.kind='timer'
                    AND c.state='SKIPPED' AND c.run_id IS NULL
                    AND c.trigger_version=current_row.state_version
                    AND c.scope_hash=current_row.scope_hash AND c.error_code IS NOT NULL
                    AND c.error_code ~ '^[A-Z][A-Z0-9_]{{0,63}}$';
            IF NOT FOUND THEN RETURN false; END IF;
            UPDATE public.json_triggers t SET state='NEEDS_ATTENTION',
                state_version=t.state_version+1,next_due_at=NULL,authorized_at=NULL,
                error_code=evidence.error_code,updated_at=clock_timestamp()
                WHERE t.id=current_row.id AND t.workspace_id=current_row.workspace_id
                    AND t.kind='timer' AND t.state='ACTIVE'
                    AND t.state_version=expected_version AND t.scope_hash=current_row.scope_hash;
            RETURN FOUND;
        END $$
        """,
        ARCHIVER,
    )
    op.execute(f"GRANT EXECUTE ON FUNCTION json_trigger_retire(uuid,integer,uuid) TO {WORKER}")


def _runtime_policies() -> None:
    authority = _timer_authority("t")
    op.execute(
        f"CREATE POLICY workflow_revisions_json_timer ON workflow_revisions FOR SELECT "
        f"TO {WORKER} USING(EXISTS(SELECT 1 FROM public.json_triggers t WHERE "
        "t.workspace_id=workflow_revisions.workspace_id AND "
        "t.workflow_id=workflow_revisions.workflow_id AND "
        f"t.revision=workflow_revisions.revision AND {authority}))"
    )
    op.execute(
        f"CREATE POLICY runtime_capacity_json_timer ON runtime_workspace_capacity "
        f"FOR ALL TO {WORKER} USING(EXISTS(SELECT 1 FROM public.json_triggers t "
        f"WHERE t.workspace_id=runtime_workspace_capacity.workspace_id AND {authority})) "
        "WITH CHECK(EXISTS(SELECT 1 FROM public.json_triggers t WHERE "
        f"t.workspace_id=runtime_workspace_capacity.workspace_id AND {authority}))"
    )
    approved = f"""
        EXISTS(SELECT 1 FROM public.json_trigger_commands c
            JOIN public.json_triggers t ON t.id=c.trigger_id
                AND t.workspace_id=c.workspace_id AND t.owner_user_id=c.owner_user_id
            JOIN public.workflow_revisions v ON v.workspace_id=t.workspace_id
                AND v.workflow_id=t.workflow_id AND v.revision=t.revision
            WHERE c.run_id=runs.id AND c.kind='timer' AND c.state='ADMITTING'
                AND c.trigger_version=t.state_version AND c.scope_hash=t.scope_hash
                AND {authority} AND runs.workspace_id=t.workspace_id
                AND runs.workflow_id=t.workflow_id AND runs.revision=t.revision
                AND runs.initiator_user_id=t.owner_user_id
                AND runs.definition=v.definition AND runs.definition_hash=v.definition_hash
                AND t.definition_hash=v.definition_hash AND runs.execution_hash=v.execution_hash
                AND t.execution_hash=v.execution_hash
                AND runs.pinned_dependencies=v.pinned_dependencies
                AND runs.inputs=t.inputs AND runs.artifact_snapshots='[]'::jsonb
                AND runs.max_attempts=1
                AND runs.expires_at<=runs.created_at+make_interval(secs=>t.run_timeout_seconds)
                AND runs.idempotency_key='json-trigger:'||replace(c.id::text,'-','')
                AND NOT public.scheduling_workflow_busy(t.workspace_id,t.workflow_id)
                AND jsonb_array_length(v.definition->'nodes') BETWEEN 1 AND 100
                AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements(v.definition->'nodes') n
                    WHERE n->>'type'<>'python.function' OR n->>'type_version'<>'1.0.0'
                        OR COALESCE(n->'config'->>'approved_source_hash','')!~'^[0-9a-f]{{64}}$'))
    """
    run_scope = (
        "EXISTS(SELECT 1 FROM public.json_trigger_commands c JOIN public.json_triggers t "
        "ON t.id=c.trigger_id AND t.workspace_id=c.workspace_id AND "
        "t.owner_user_id=c.owner_user_id WHERE c.run_id=runs.id AND c.kind='timer' "
        f"AND c.state IN ('ADMITTING','ADMITTED') AND {authority})"
    )
    op.execute(
        f"CREATE POLICY runs_json_timer_read ON runs FOR SELECT TO {WORKER} USING({run_scope})"
    )
    op.execute(
        f"CREATE POLICY runs_json_timer_admit ON runs FOR INSERT TO {WORKER} "
        "WITH CHECK(state='QUEUED' AND state_version=1 AND outputs IS NULL "
        "AND error_code IS NULL AND started_at IS NULL AND finished_at IS NULL AND "
        + approved
        + ")"
    )
    for table in ("run_steps", "runtime_outbox", "run_events"):
        scope = (
            "EXISTS(SELECT 1 FROM public.json_trigger_commands c JOIN public.runs r "
            "ON r.id=c.run_id JOIN public.json_triggers t ON t.id=c.trigger_id "
            "AND t.workspace_id=c.workspace_id AND t.owner_user_id=c.owner_user_id "
            f"WHERE c.run_id={table}.run_id AND c.workspace_id={table}.workspace_id "
            f"AND c.kind='timer' AND c.state IN ('ADMITTING','ADMITTED') AND {authority})"
        )
        write_scope = scope.replace("IN ('ADMITTING','ADMITTED')", "='ADMITTING'")
        if table == "run_steps":
            write_scope += (
                " AND attempts=0 AND wake_version=1 AND "
                "((ordinal=0 AND state='READY') OR (ordinal>0 AND state='PENDING'))"
            )
        elif table == "run_events":
            write_scope += (
                " AND sequence=1 AND event_type='run.accepted' AND state='QUEUED' "
                "AND step_id IS NULL AND node_id IS NULL AND error_code IS NULL"
            )
        op.execute(
            f"CREATE POLICY {table}_json_timer_read ON {table} FOR SELECT TO {WORKER} "
            f"USING({scope})"
        )
        op.execute(
            f"CREATE POLICY {table}_json_timer_create ON {table} FOR INSERT TO {WORKER} "
            f"WITH CHECK({write_scope})"
        )


def _archive() -> None:
    _install(
        "json_triggers_pause_archived_workflow()",
        """
        CREATE FUNCTION json_triggers_pause_archived_workflow() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$ BEGIN
            IF TG_RELID<>'public.workflows'::regclass OR TG_OP<>'UPDATE' THEN
                RAISE EXCEPTION 'JSON_TRIGGER_ARCHIVE_SCOPE' USING ERRCODE='42501'; END IF;
            IF OLD.lifecycle_state IS DISTINCT FROM NEW.lifecycle_state
                AND NEW.lifecycle_state='ARCHIVED' THEN
                IF EXISTS(SELECT 1 FROM public.json_triggers t WHERE
                    t.workspace_id=NEW.workspace_id AND t.workflow_id=NEW.id
                    AND t.state<>'REVOKED' AND t.state_version>=2147483647) THEN
                    RAISE EXCEPTION 'JSON_TRIGGER_VERSION' USING ERRCODE='40001'; END IF;
                UPDATE public.json_triggers SET state='PAUSED',state_version=state_version+1,
                    next_due_at=NULL,authorized_at=NULL,error_code='WORKFLOW_ARCHIVED',
                    updated_at=clock_timestamp() WHERE workspace_id=NEW.workspace_id
                    AND workflow_id=NEW.id AND state<>'REVOKED';
            END IF;
            RETURN NEW;
        END $$
        """,
        ARCHIVER,
    )
    op.execute(
        "CREATE TRIGGER json_triggers_pause_archived_workflow AFTER UPDATE ON workflows "
        "FOR EACH ROW EXECUTE FUNCTION json_triggers_pause_archived_workflow()"
    )
    _install(
        "json_trigger_archived_write_guard()",
        """
        CREATE FUNCTION json_trigger_archived_write_guard() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$ BEGIN
            IF NOT pg_try_advisory_xact_lock_shared(hashtextextended(NEW.workspace_id::text,0)) THEN
                RAISE EXCEPTION 'WORKFLOW_LIFECYCLE_BUSY' USING ERRCODE='40001'; END IF;
            IF EXISTS(SELECT 1 FROM public.workflows w WHERE w.id=NEW.workflow_id
                AND w.workspace_id=NEW.workspace_id AND w.lifecycle_state='ARCHIVED') THEN
                IF TG_OP='UPDATE' AND NEW.state IN ('PAUSED','REVOKED','NEEDS_ATTENTION')
                    AND NEW.next_due_at IS NULL AND NEW.authorized_at IS NULL THEN
                    RETURN NEW; END IF;
                RAISE EXCEPTION 'WORKFLOW_ARCHIVED' USING ERRCODE='42501';
            END IF;
            RETURN NEW;
        END $$
        """,
        ARCHIVER,
    )
    op.execute(
        "CREATE TRIGGER json_trigger_archived_write_guard BEFORE INSERT OR UPDATE "
        "ON json_triggers FOR EACH ROW EXECUTE FUNCTION json_trigger_archived_write_guard()"
    )


def _purge() -> None:
    for table in ("json_trigger_commands", "json_triggers"):
        for role in (ARCHIVER, PURGER):
            op.execute(f"GRANT SELECT(workspace_id) ON {table} TO {role}")
            op.execute(
                f"CREATE POLICY {table}_{role}_counts ON {table} FOR SELECT TO {role} USING(true)"
            )
        op.execute(f"GRANT DELETE ON {table} TO {PURGER}")
        op.execute(
            f"CREATE POLICY {table}_purge_delete ON {table} FOR DELETE TO {PURGER} "
            "USING(public.operations_purge_authorized(workspace_id))"
        )
    before = "'record_counts',jsonb_build_object("
    counts = (
        "'json_trigger_commands',(SELECT count(*) FROM public.json_trigger_commands "
        "WHERE workspace_id=scope),'json_triggers',(SELECT count(*) FROM public.json_triggers "
        "WHERE workspace_id=scope),"
    )
    for name, arguments in SNAPSHOTS[1:3]:
        _replace_function(name, arguments, before, before + counts)
    deletes = (
        "DELETE FROM public.json_trigger_commands WHERE workspace_id=c.workspace_id;\n"
        "DELETE FROM public.json_triggers WHERE workspace_id=c.workspace_id;\n"
    )
    _replace_function(
        "operations_purge_delete_content",
        "uuid,uuid",
        "DELETE FROM public.source_import_job_files",
        deletes + "DELETE FROM public.source_import_job_files",
    )
    first = "IF EXISTS(SELECT 1 FROM public.source_poll_occurrences"
    checks = (
        "IF EXISTS(SELECT 1 FROM public.json_trigger_commands WHERE workspace_id=c.workspace_id) "
        "OR EXISTS(SELECT 1 FROM public.json_triggers WHERE workspace_id=c.workspace_id) "
        "OR EXISTS(SELECT 1 FROM public.source_poll_occurrences"
    )
    _replace_function("operations_purge_delete_content", "uuid,uuid", first, checks)
    complete = "c.content_deleted_at IS NULL OR EXISTS(SELECT 1 FROM public.source_poll_occurrences"
    complete_checks = (
        "c.content_deleted_at IS NULL OR EXISTS(SELECT 1 FROM public.json_trigger_commands "
        "WHERE workspace_id=c.workspace_id) OR EXISTS(SELECT 1 FROM public.json_triggers "
        "WHERE workspace_id=c.workspace_id) OR EXISTS(SELECT 1 FROM public.source_poll_occurrences"
    )
    _replace_function("operations_purge_complete", "uuid,uuid", complete, complete_checks)


def _replace_function(name: str, arguments: str, before: str, after: str) -> None:
    op.execute(f"""
        DO $migration$ DECLARE original text; BEGIN
            original=pg_get_functiondef('public.{name}({arguments})'::regprocedure);
            IF strpos(original,'{before.replace("'", "''")}')=0 THEN
                RAISE EXCEPTION 'JSON trigger migration prerequisite differs'; END IF;
            EXECUTE replace(original,'{before.replace("'", "''")}',
                '{after.replace("'", "''")}');
        END $migration$
    """)


def _readiness(value: str) -> None:
    op.execute(f"""
        CREATE OR REPLACE FUNCTION conceptflowai_schema_revision() RETURNS text
        LANGUAGE sql STABLE SET search_path=pg_catalog AS $$ SELECT '{value}'::text $$
    """)
    op.execute("REVOKE ALL ON FUNCTION conceptflowai_schema_revision() FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION conceptflowai_schema_revision() TO {APP}")


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS(SELECT 1 FROM json_triggers) OR
                EXISTS(SELECT 1 FROM json_trigger_commands) THEN
                RAISE EXCEPTION 'Cannot downgrade retained JSON trigger authority or history';
            END IF;
        END $$
    """)
    op.execute("DROP TRIGGER json_triggers_pause_archived_workflow ON workflows")
    op.execute("DROP FUNCTION json_triggers_pause_archived_workflow()")
    for table in ("run_steps", "runtime_outbox", "run_events"):
        op.execute(f"DROP POLICY {table}_json_timer_create ON {table}")
        op.execute(f"DROP POLICY {table}_json_timer_read ON {table}")
    for table, policy in (
        ("runs", "runs_json_timer_admit"),
        ("runs", "runs_json_timer_read"),
        ("runtime_workspace_capacity", "runtime_capacity_json_timer"),
        ("workflow_revisions", "workflow_revisions_json_timer"),
    ):
        op.execute(f"DROP POLICY {policy} ON {table}")
    op.execute("DROP FUNCTION json_trigger_webhook_identity(uuid,text)")
    op.execute("DROP FUNCTION json_trigger_retire(uuid,integer,uuid)")
    for table in ("workflows", "workspaces"):
        op.execute(f"DROP POLICY {table}_json_identity ON {table}")
    op.execute(f"REVOKE SELECT(id,workspace_id,lifecycle_state) ON workflows FROM {HELPER}")
    op.execute(f"REVOKE SELECT(id,lifecycle_state) ON workspaces FROM {HELPER}")
    for name, arguments in SNAPSHOTS:
        snapshot = name + "_before_json_triggers"
        op.execute(f"""
            DO $migration$ DECLARE original text; BEGIN
                original=pg_get_functiondef('public.{snapshot}({arguments})'::regprocedure);
                EXECUTE replace(original,'FUNCTION public.{snapshot}(',
                    'FUNCTION public.{name}(');
            END $migration$
        """)
        op.execute(f"DROP FUNCTION public.{snapshot}({arguments})")
    op.execute("DROP TRIGGER json_trigger_archived_write_guard ON json_triggers")
    op.execute("DROP FUNCTION json_trigger_archived_write_guard()")
    op.execute("DROP TRIGGER json_trigger_command_guard ON json_trigger_commands")
    op.execute("DROP FUNCTION json_trigger_command_guard()")
    op.execute("DROP TRIGGER json_trigger_snapshot_guard ON json_triggers")
    op.execute("DROP FUNCTION json_trigger_snapshot_guard()")
    op.drop_table("json_trigger_commands")
    op.drop_table("json_triggers")
    _readiness(down_revision or "")
