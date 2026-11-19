"""Reversible workflow archival, private library metadata and admission fences.

Revision ID: 0017_workflow_lifecycle
Revises: 0016_generated_artifact_trigger
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017_workflow_lifecycle"
down_revision: str | None = "0016_generated_artifact_trigger"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

HELPER = "conceptflowai_operations_authorizer"
PURGER = "conceptflowai_purge_authorizer"
REWRITTEN = (
    ("operations_workspace_plan", "uuid"),
    ("operations_purge_plan", "uuid,uuid"),
)
ACTOR = "NULLIF(current_setting('app.user_id',true),'')::uuid"
SCOPE = "NULLIF(current_setting('app.workspace_id',true),'')::uuid"
GUARDED = {
    "workflow_drafts": "INSERT OR UPDATE",
    "workflow_revisions": "INSERT",
    "runs": "INSERT",
    "schedule_bindings": "INSERT OR UPDATE",
    "planning_jobs": "INSERT",
    "delivery_standing_authorizations": "INSERT",
}


def _install(signature: str, body: str) -> None:
    op.execute(body)
    op.execute(f"ALTER FUNCTION {signature} OWNER TO {HELPER}")
    op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")


def _readiness(value: str) -> None:
    op.execute(f"""
        CREATE OR REPLACE FUNCTION conceptflowai_schema_revision() RETURNS text
        LANGUAGE sql STABLE SET search_path=pg_catalog AS $$ SELECT '{value}'::text $$
    """)
    op.execute("REVOKE ALL ON FUNCTION conceptflowai_schema_revision() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION conceptflowai_schema_revision() TO conceptflowai_app")


def upgrade() -> None:
    op.add_column(
        "workflows",
        sa.Column("lifecycle_state", sa.String(16), nullable=False, server_default="ACTIVE"),
    )
    op.add_column(
        "workflows",
        sa.Column("lifecycle_version", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column("workflows", sa.Column("archived_at", sa.DateTime(timezone=True)))
    op.create_check_constraint(
        "ck_workflows_lifecycle",
        "workflows",
        "lifecycle_state IN ('ACTIVE','ARCHIVED') AND lifecycle_version>0 AND "
        "((lifecycle_state='ACTIVE' AND archived_at IS NULL) OR "
        "(lifecycle_state='ARCHIVED' AND archived_at IS NOT NULL))",
    )
    op.create_table(
        "workflow_lifecycle_commands",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("workflow_id", sa.Uuid(), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("lifecycle_state", sa.String(16), nullable=False),
        sa.Column("lifecycle_version", sa.Integer(), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True)),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(
            ["workspace_id", "workflow_id"],
            ["workflows.workspace_id", "workflows.id"],
            name="fk_workflow_lifecycle_workflow",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "workflow_id", "actor_user_id", "idempotency_key", name="uq_workflow_lifecycle_command"
        ),
        sa.UniqueConstraint(
            "workflow_id", "lifecycle_version", name="uq_workflow_lifecycle_version"
        ),
        sa.CheckConstraint(
            "request_hash ~ '^[0-9a-f]{64}$' AND length(idempotency_key) BETWEEN 1 AND 128",
            name="ck_workflow_lifecycle_command",
        ),
        sa.CheckConstraint(
            "lifecycle_state IN ('ACTIVE','ARCHIVED') AND lifecycle_version>1 AND "
            "((lifecycle_state='ACTIVE' AND archived_at IS NULL) OR "
            "(lifecycle_state='ARCHIVED' AND archived_at IS NOT NULL))",
            name="ck_workflow_lifecycle_result",
        ),
    )
    _permissions()
    _projection()
    _transition()
    _guards()
    _plan_counts()
    _readiness(revision)


def _permissions() -> None:
    op.execute(f"""
        DO $$ BEGIN
            IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='{HELPER}' AND
                NOT (rolcanlogin OR rolsuper OR rolbypassrls OR rolinherit OR rolcreatedb OR
                     rolcreaterole OR rolreplication)) OR EXISTS(
                SELECT 1 FROM pg_auth_members a JOIN pg_roles r
                ON r.oid=a.member OR r.oid=a.roleid WHERE r.rolname='{HELPER}') THEN
                RAISE EXCEPTION 'Workflow archival requires the restricted metadata authorizer';
            END IF;
        END $$
    """)
    op.execute(
        f"GRANT SELECT(id,lifecycle_state,lifecycle_version,archived_at,updated_at),"
        f"UPDATE(lifecycle_state,lifecycle_version,archived_at,updated_at) ON workflows TO {HELPER}"
    )
    op.execute(
        "GRANT SELECT(id,workflow_id,owner_user_id,state_version,next_due_at,authorized_at,"
        "error_code,updated_at),"
        "UPDATE(state,state_version,next_due_at,authorized_at,error_code,updated_at) "
        f"ON schedule_bindings TO {HELPER}"
    )
    # Existing workspace ledger triggers call this invoker projection when the
    # metadata-only authorizer pauses bindings; it already reads these columns.
    op.execute(f"GRANT EXECUTE ON FUNCTION workspace_active(uuid) TO {HELPER}")
    for table in ("workflows", "schedule_bindings"):
        op.execute(
            f"CREATE POLICY {table}_archive_authorizer ON {table} FOR UPDATE TO {HELPER} "
            "USING(true) WITH CHECK(true)"
        )
    op.execute("ALTER TABLE workflow_lifecycle_commands ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE workflow_lifecycle_commands FORCE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON workflow_lifecycle_commands FROM PUBLIC")
    op.execute(f"GRANT SELECT,INSERT ON workflow_lifecycle_commands TO {HELPER}")
    op.execute(
        "CREATE POLICY workflow_lifecycle_authorizer_read ON workflow_lifecycle_commands "
        f"FOR SELECT TO {HELPER} USING(true)"
    )
    op.execute(
        "CREATE POLICY workflow_lifecycle_authorizer_insert ON workflow_lifecycle_commands "
        f"FOR INSERT TO {HELPER} WITH CHECK(true)"
    )


def _projection() -> None:
    _install(
        "workflow_active(uuid,uuid)",
        f"""
        CREATE FUNCTION workflow_active(workflow uuid,workspace uuid) RETURNS boolean
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE caller text; actor uuid; declared uuid; authorized boolean; BEGIN
            actor={ACTOR}; declared={SCOPE};
            caller=COALESCE(NULLIF(current_setting('role',true),'none'),session_user::text);
            IF workflow IS NULL OR workspace IS NULL OR
                (declared IS NOT NULL AND declared<>workspace) THEN RETURN false; END IF;
            IF caller='conceptflowai_app' THEN
                authorized=EXISTS(SELECT 1 FROM public.memberships m JOIN public.users u
                    ON u.id=m.user_id WHERE m.workspace_id=workspace AND m.user_id=actor
                    AND u.active);
            ELSIF caller='conceptflowai_scheduler_worker' THEN
                authorized=EXISTS(SELECT 1 FROM public.schedule_bindings b
                    JOIN public.memberships m ON m.workspace_id=b.workspace_id
                    AND m.user_id=b.owner_user_id JOIN public.users u ON u.id=m.user_id
                    WHERE b.workspace_id=workspace AND b.workflow_id=workflow AND u.active
                    AND m.role IN ('owner','admin','builder'));
            ELSE RETURN false; END IF;
            IF NOT authorized THEN RETURN false; END IF;
            PERFORM pg_advisory_xact_lock_shared(hashtextextended(workspace::text,0));
            RETURN EXISTS(SELECT 1 FROM public.workflows w JOIN public.workspaces s
                ON s.id=w.workspace_id WHERE w.id=workflow AND w.workspace_id=workspace
                AND w.lifecycle_state='ACTIVE' AND s.lifecycle_state='ACTIVE'
                AND ((caller='conceptflowai_app' AND EXISTS(SELECT 1 FROM public.memberships m
                    JOIN public.users u ON u.id=m.user_id WHERE m.workspace_id=workspace
                    AND m.user_id=actor AND u.active)) OR
                (caller='conceptflowai_scheduler_worker' AND EXISTS(
                    SELECT 1 FROM public.schedule_bindings b JOIN public.memberships m
                    ON m.workspace_id=b.workspace_id AND m.user_id=b.owner_user_id
                    JOIN public.users u ON u.id=m.user_id WHERE b.workspace_id=workspace
                    AND b.workflow_id=workflow AND u.active AND m.role IN
                    ('owner','admin','builder')))));
        END $$
    """,
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION workflow_active(uuid,uuid) TO "
        "conceptflowai_app,conceptflowai_scheduler_worker"
    )


def _transition() -> None:
    _install(
        "workflow_set_lifecycle(uuid,integer,boolean,text,text)",
        f"""
        CREATE FUNCTION workflow_set_lifecycle(workflow uuid,expected integer,archive boolean,
            command_key text,command_hash text) RETURNS jsonb
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE actor uuid; declared uuid; workspace uuid; current_row record;
            prior public.workflow_lifecycle_commands; result public.workflow_lifecycle_commands;
            actor_role text; changed timestamptz; BEGIN
            actor={ACTOR}; declared={SCOPE};
            IF actor IS NULL OR expected IS NULL OR expected<1 OR archive IS NULL OR
                command_key IS NULL OR command_key!~'^[A-Za-z0-9._:-]{{1,128}}$' OR
                command_hash IS NULL OR command_hash!~'^[0-9a-f]{{64}}$' THEN
                RETURN jsonb_build_object('status','conflict'); END IF;
            SELECT w.workspace_id INTO workspace FROM public.workflows w WHERE w.id=workflow;
            IF workspace IS NULL OR (declared IS NOT NULL AND declared<>workspace) THEN
                RETURN jsonb_build_object('status','not_found'); END IF;
            SELECT m.role INTO actor_role FROM public.memberships m JOIN public.users u
                ON u.id=m.user_id JOIN public.workspaces s ON s.id=m.workspace_id
                WHERE m.workspace_id=workspace AND m.user_id=actor AND u.active
                AND s.lifecycle_state='ACTIVE';
            IF actor_role IS NULL THEN RETURN jsonb_build_object('status','not_found'); END IF;
            IF actor_role NOT IN ('owner','admin','builder') THEN
                RETURN jsonb_build_object('status','permission_denied'); END IF;
            PERFORM pg_advisory_xact_lock(hashtextextended(workspace::text,0));
            SELECT w.id,w.workspace_id,w.lifecycle_state,w.lifecycle_version,w.archived_at,
                w.updated_at INTO current_row FROM public.workflows w WHERE w.id=workflow
                AND w.workspace_id=workspace FOR UPDATE;
            SELECT m.role INTO actor_role FROM public.memberships m JOIN public.users u
                ON u.id=m.user_id JOIN public.workspaces s ON s.id=m.workspace_id
                WHERE m.workspace_id=workspace AND m.user_id=actor AND u.active
                AND s.lifecycle_state='ACTIVE';
            IF current_row.id IS NULL OR actor_role IS NULL THEN
                RETURN jsonb_build_object('status','not_found'); END IF;
            IF actor_role NOT IN ('owner','admin','builder') THEN
                RETURN jsonb_build_object('status','permission_denied'); END IF;
            SELECT * INTO prior FROM public.workflow_lifecycle_commands c
                WHERE c.workflow_id=workflow AND c.actor_user_id=actor
                AND c.idempotency_key=command_key;
            IF prior.id IS NOT NULL THEN
                IF prior.request_hash<>command_hash OR prior.lifecycle_version::bigint<>
                    expected::bigint+1 OR prior.lifecycle_state<>
                    (CASE WHEN archive THEN 'ARCHIVED' ELSE 'ACTIVE' END) THEN
                    RETURN jsonb_build_object('status','idempotency_conflict'); END IF;
                result=prior;
            ELSE
                IF current_row.lifecycle_version<>expected OR expected>=2147483647 OR
                    (archive AND current_row.lifecycle_state<>'ACTIVE') OR
                    (NOT archive AND current_row.lifecycle_state<>'ARCHIVED') OR
                    (archive AND EXISTS(SELECT 1 FROM public.schedule_bindings b
                        WHERE b.workspace_id=workspace AND b.workflow_id=workflow
                        AND b.state_version>=2147483647)) THEN
                    RETURN jsonb_build_object('status','conflict'); END IF;
                changed=clock_timestamp();
                UPDATE public.workflows w SET
                    lifecycle_state=CASE WHEN archive THEN 'ARCHIVED' ELSE 'ACTIVE' END,
                    lifecycle_version=w.lifecycle_version+1,
                    archived_at=CASE WHEN archive THEN changed ELSE NULL END,updated_at=changed
                    WHERE w.id=workflow;
                IF archive THEN
                    UPDATE public.schedule_bindings b SET state='PAUSED',
                        state_version=b.state_version+1,next_due_at=NULL,authorized_at=NULL,
                        error_code='WORKFLOW_ARCHIVED',updated_at=changed
                        WHERE b.workspace_id=workspace AND b.workflow_id=workflow;
                END IF;
                INSERT INTO public.workflow_lifecycle_commands(id,workspace_id,workflow_id,
                    actor_user_id,idempotency_key,request_hash,lifecycle_state,lifecycle_version,
                    archived_at,updated_at) VALUES(gen_random_uuid(),workspace,workflow,actor,
                    command_key,command_hash,CASE WHEN archive THEN 'ARCHIVED' ELSE 'ACTIVE' END,
                    expected+1,CASE WHEN archive THEN changed ELSE NULL END,changed)
                    RETURNING * INTO result;
            END IF;
            RETURN jsonb_build_object('status','ok','workflow_id',result.workflow_id,
                'workspace_id',result.workspace_id,'lifecycle_state',result.lifecycle_state,
                'lifecycle_version',result.lifecycle_version,'archived_at',result.archived_at,
                'updated_at',result.updated_at);
        END $$
    """,
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION workflow_set_lifecycle(uuid,integer,boolean,text,text) "
        "TO conceptflowai_app"
    )


def _guards() -> None:
    op.execute(f"""
        CREATE FUNCTION workflow_lifecycle_guard() RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY INVOKER SET search_path=pg_catalog AS $$ BEGIN
            IF TG_RELID<>'public.workflows'::regclass OR TG_OP NOT IN ('INSERT','UPDATE') THEN
                RAISE EXCEPTION 'Invalid workflow lifecycle trigger' USING ERRCODE='42501'; END IF;
            IF NOT pg_try_advisory_xact_lock_shared(hashtextextended(NEW.workspace_id::text,0)) THEN
                RAISE EXCEPTION 'WORKFLOW_LIFECYCLE_BUSY' USING ERRCODE='40001'; END IF;
            IF TG_OP='INSERT' THEN
                IF NEW.lifecycle_state<>'ACTIVE' OR NEW.lifecycle_version<>1 OR
                    NEW.archived_at IS NOT NULL THEN
                    RAISE EXCEPTION 'WORKFLOW_LIFECYCLE_INVALID' USING ERRCODE='42501'; END IF;
                RETURN NEW;
            END IF;
            IF ROW(NEW.lifecycle_state,NEW.lifecycle_version,NEW.archived_at) IS DISTINCT FROM
                ROW(OLD.lifecycle_state,OLD.lifecycle_version,OLD.archived_at) THEN
                IF current_user<>'{HELPER}' OR NEW.lifecycle_version<>OLD.lifecycle_version+1 OR
                    NEW.lifecycle_state=OLD.lifecycle_state OR
                    (to_jsonb(NEW)-ARRAY['lifecycle_state','lifecycle_version','archived_at',
                        'updated_at']) IS DISTINCT FROM
                    (to_jsonb(OLD)-ARRAY['lifecycle_state','lifecycle_version','archived_at',
                        'updated_at']) THEN
                    RAISE EXCEPTION 'WORKFLOW_LIFECYCLE_INVALID' USING ERRCODE='42501'; END IF;
                RETURN NEW;
            END IF;
            IF OLD.lifecycle_state='ARCHIVED' THEN
                RAISE EXCEPTION 'WORKFLOW_ARCHIVED' USING ERRCODE='42501'; END IF;
            RETURN NEW;
        END $$
    """)
    op.execute("REVOKE ALL ON FUNCTION workflow_lifecycle_guard() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER workflow_lifecycle_guard BEFORE INSERT OR UPDATE ON workflows "
        "FOR EACH ROW EXECUTE FUNCTION workflow_lifecycle_guard()"
    )
    _install(
        "workflow_archived_write_guard()",
        """
        CREATE FUNCTION workflow_archived_write_guard() RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE target uuid; archived boolean; BEGIN
            IF TG_RELID='public.workflow_drafts'::regclass AND TG_OP IN ('INSERT','UPDATE') THEN
                target=NEW.workflow_id;
            ELSIF TG_RELID='public.workflow_revisions'::regclass AND TG_OP='INSERT' THEN
                target=NEW.workflow_id;
            ELSIF TG_RELID='public.runs'::regclass AND TG_OP='INSERT' THEN
                target=NEW.workflow_id;
            ELSIF TG_RELID='public.schedule_bindings'::regclass
                AND TG_OP IN ('INSERT','UPDATE') THEN
                target=NEW.workflow_id;
            ELSIF TG_RELID='public.planning_jobs'::regclass AND TG_OP='INSERT' THEN
                target=NEW.target_workflow_id;
                IF target IS NULL THEN RETURN NEW; END IF;
            ELSIF TG_RELID='public.delivery_standing_authorizations'::regclass
                AND TG_OP='INSERT' THEN
                target=NEW.workflow_id;
            ELSE RAISE EXCEPTION 'Invalid workflow archive trigger' USING ERRCODE='42501'; END IF;
            IF NOT pg_try_advisory_xact_lock_shared(hashtextextended(NEW.workspace_id::text,0)) THEN
                RAISE EXCEPTION 'WORKFLOW_LIFECYCLE_BUSY' USING ERRCODE='40001'; END IF;
            SELECT w.lifecycle_state='ARCHIVED' INTO archived FROM public.workflows w
                WHERE w.id=target AND w.workspace_id=NEW.workspace_id;
            -- These relations retain hard composite workflow/revision foreign
            -- keys. Let those reject absent parents with their established SQL
            -- classification rather than turning a foreign-key error into an
            -- archival permission error.
            IF NOT FOUND OR NOT archived THEN RETURN NEW; END IF;
            IF TG_RELID='public.schedule_bindings'::regclass AND TG_OP='UPDATE' THEN
                IF NEW.state IN ('PAUSED','NEEDS_ATTENTION') AND NEW.next_due_at IS NULL
                    AND NEW.authorized_at IS NULL AND NEW.state_version>=OLD.state_version
                    AND NEW.state_version<=OLD.state_version+1 AND
                    (to_jsonb(NEW)-ARRAY['state','state_version','next_due_at','authorized_at',
                        'error_code','updated_at']) IS NOT DISTINCT FROM
                    (to_jsonb(OLD)-ARRAY['state','state_version','next_due_at','authorized_at',
                        'error_code','updated_at']) THEN RETURN NEW; END IF;
            END IF;
            RAISE EXCEPTION 'WORKFLOW_ARCHIVED' USING ERRCODE='42501';
        END $$
    """,
    )
    for table, operations in GUARDED.items():
        op.execute(
            f"CREATE TRIGGER workflow_archived_write_guard BEFORE {operations} ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION workflow_archived_write_guard()"
        )
    op.execute("""
        CREATE FUNCTION workflow_lifecycle_command_immutable() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN
            RAISE EXCEPTION 'Workflow lifecycle acknowledgements are immutable'
                USING ERRCODE='42501';
        END $$
    """)
    op.execute("REVOKE ALL ON FUNCTION workflow_lifecycle_command_immutable() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER workflow_lifecycle_command_immutable BEFORE UPDATE ON "
        "workflow_lifecycle_commands FOR EACH ROW "
        "EXECUTE FUNCTION workflow_lifecycle_command_immutable()"
    )


def _plan_counts() -> None:
    # The deletion plans count every workspace content table. Preserve the
    # preceding functions exactly, including their source-polling additions.
    op.execute(f"GRANT SELECT(workspace_id) ON workflow_lifecycle_commands TO {PURGER}")
    op.execute(
        "CREATE POLICY workflow_lifecycle_purge_metadata ON workflow_lifecycle_commands "
        f"FOR SELECT TO {PURGER} USING(true)"
    )
    before = "'record_counts',jsonb_build_object("
    count = (
        "'workflow_lifecycle_commands',(SELECT count(*) FROM public.workflow_lifecycle_commands "
        "WHERE workspace_id=scope),"
    )
    for name, arguments in REWRITTEN:
        snapshot = name + "_before_workflow_lifecycle"
        op.execute(f"""
            DO $migration$ DECLARE original text; changed text; principal text; BEGIN
                original=pg_get_functiondef('public.{name}({arguments})'::regprocedure);
                IF strpos(original,'{before.replace("'", "''")}')=0 THEN
                    RAISE EXCEPTION 'Workflow lifecycle plan prerequisite differs'; END IF;
                SELECT pg_get_userbyid(proowner) INTO principal FROM pg_proc
                    WHERE oid='public.{name}({arguments})'::regprocedure;
                EXECUTE replace(original,'FUNCTION public.{name}(',
                    'FUNCTION public.{snapshot}(');
                EXECUTE format('ALTER FUNCTION public.{snapshot}({arguments}) OWNER TO %I',
                    principal);
                REVOKE ALL ON FUNCTION public.{snapshot}({arguments}) FROM PUBLIC;
                changed=replace(original,'{before.replace("'", "''")}',
                    '{(before + count).replace("'", "''")}');
                EXECUTE changed;
            END $migration$
        """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS(SELECT 1 FROM workflows WHERE lifecycle_state<>'ACTIVE' OR
                lifecycle_version<>1 OR archived_at IS NOT NULL) OR
                EXISTS(SELECT 1 FROM workflow_lifecycle_commands) THEN
                RAISE EXCEPTION 'Cannot downgrade retained workflow lifecycle history'; END IF;
        END $$
    """)
    for name, arguments in REWRITTEN:
        snapshot = name + "_before_workflow_lifecycle"
        op.execute(f"""
            DO $migration$ DECLARE original text; BEGIN
                original=pg_get_functiondef(
                    'public.{snapshot}({arguments})'::regprocedure);
                EXECUTE replace(original,'FUNCTION public.{snapshot}(',
                    'FUNCTION public.{name}(');
            END $migration$
        """)
        op.execute(f"DROP FUNCTION public.{snapshot}({arguments})")
    for table in GUARDED:
        op.execute(f"DROP TRIGGER workflow_archived_write_guard ON {table}")
    op.execute("DROP FUNCTION workflow_archived_write_guard()")
    op.execute("DROP TRIGGER workflow_lifecycle_guard ON workflows")
    op.execute("DROP FUNCTION workflow_lifecycle_guard()")
    op.execute("DROP FUNCTION workflow_set_lifecycle(uuid,integer,boolean,text,text)")
    op.execute("DROP FUNCTION workflow_active(uuid,uuid)")
    op.execute("DROP TRIGGER workflow_lifecycle_command_immutable ON workflow_lifecycle_commands")
    op.execute("DROP FUNCTION workflow_lifecycle_command_immutable()")
    op.drop_table("workflow_lifecycle_commands")
    for table in ("workflows", "schedule_bindings"):
        op.execute(f"DROP POLICY {table}_archive_authorizer ON {table}")
    op.execute(
        f"REVOKE SELECT(id,lifecycle_state,lifecycle_version,archived_at,updated_at),"
        "UPDATE(lifecycle_state,lifecycle_version,archived_at,updated_at) "
        f"ON workflows FROM {HELPER}"
    )
    op.execute(
        "REVOKE SELECT(id,workflow_id,owner_user_id,state_version,next_due_at,authorized_at,"
        "error_code,updated_at),"
        "UPDATE(state,state_version,next_due_at,authorized_at,error_code,updated_at) "
        f"ON schedule_bindings FROM {HELPER}"
    )
    op.execute(f"REVOKE EXECUTE ON FUNCTION workspace_active(uuid) FROM {HELPER}")
    op.drop_constraint("ck_workflows_lifecycle", "workflows", type_="check")
    op.drop_column("workflows", "archived_at")
    op.drop_column("workflows", "lifecycle_version")
    op.drop_column("workflows", "lifecycle_state")
    _readiness("0016_generated_artifact_trigger")
