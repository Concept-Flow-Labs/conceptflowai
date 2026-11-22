"""Permanently remove workflows from the library while retaining run history.

Revision ID: 0020_workflow_deletion
Revises: 0019_connector_catalog
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0020_workflow_deletion"
down_revision: str | None = "0019_connector_catalog"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP = "conceptflowai_app"
AUTHORIZER = "conceptflowai_operations_authorizer"


def _guard(*, deletion: bool) -> None:
    insert_check = "OR NEW.deleted_at IS NOT NULL" if deletion else ""
    deletion_check = (
        f"""
        IF OLD.deleted_at IS NOT NULL THEN
            RAISE EXCEPTION 'WORKFLOW_DELETED' USING ERRCODE='42501'; END IF;
        IF NEW.deleted_at IS NOT NULL THEN
            IF current_user<>'{AUTHORIZER}' OR OLD.lifecycle_state<>'ARCHIVED' OR
                (to_jsonb(NEW)-'deleted_at') IS DISTINCT FROM (to_jsonb(OLD)-'deleted_at') THEN
                RAISE EXCEPTION 'WORKFLOW_DELETION_INVALID' USING ERRCODE='42501'; END IF;
            RETURN NEW;
        END IF;
        """
        if deletion
        else ""
    )
    op.execute(f"""
        CREATE OR REPLACE FUNCTION workflow_lifecycle_guard() RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY INVOKER SET search_path=pg_catalog AS $$ BEGIN
            IF TG_RELID<>'public.workflows'::regclass OR TG_OP NOT IN ('INSERT','UPDATE') THEN
                RAISE EXCEPTION 'Invalid workflow lifecycle trigger' USING ERRCODE='42501'; END IF;
            IF NOT pg_try_advisory_xact_lock_shared(hashtextextended(NEW.workspace_id::text,0)) THEN
                RAISE EXCEPTION 'WORKFLOW_LIFECYCLE_BUSY' USING ERRCODE='40001'; END IF;
            IF TG_OP='INSERT' THEN
                IF NEW.lifecycle_state<>'ACTIVE' OR NEW.lifecycle_version<>1 OR
                    NEW.archived_at IS NOT NULL {insert_check} THEN
                    RAISE EXCEPTION 'WORKFLOW_LIFECYCLE_INVALID' USING ERRCODE='42501'; END IF;
                RETURN NEW;
            END IF;
            {deletion_check}
            IF ROW(NEW.lifecycle_state,NEW.lifecycle_version,NEW.archived_at) IS DISTINCT FROM
                ROW(OLD.lifecycle_state,OLD.lifecycle_version,OLD.archived_at) THEN
                IF current_user<>'{AUTHORIZER}' OR NEW.lifecycle_version<>OLD.lifecycle_version+1 OR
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


def _readiness(value: str) -> None:
    op.execute(f"""
        CREATE OR REPLACE FUNCTION conceptflowai_schema_revision() RETURNS text
        LANGUAGE sql STABLE SET search_path=pg_catalog AS $$ SELECT '{value}'::text $$
    """)


def _filter_archival_transition(*, deletion: bool) -> None:
    # Check visibility after the transition takes its workspace lock.
    lookup = "AND w.workspace_id=workspace FOR UPDATE;"
    live_lookup = "AND w.workspace_id=workspace AND w.deleted_at IS NULL FOR UPDATE;"
    previous, current = (lookup, live_lookup) if deletion else (live_lookup, lookup)
    op.execute(f"""
        DO $migration$ DECLARE original text; rewritten text; BEGIN
            original=pg_get_functiondef(
                'public.workflow_set_lifecycle(uuid,integer,boolean,text,text)'::regprocedure);
            rewritten=replace(original,'{previous}','{current}');
            IF original=rewritten THEN RAISE EXCEPTION 'Workflow archival lookup changed'; END IF;
            EXECUTE rewritten;
        END $migration$
    """)


def upgrade() -> None:
    op.add_column("workflows", sa.Column("deleted_at", sa.DateTime(timezone=True)))
    op.create_check_constraint(
        "ck_workflows_deleted", "workflows", "deleted_at IS NULL OR lifecycle_state='ARCHIVED'"
    )
    op.execute(f"""
        CREATE POLICY workflows_live ON workflows AS RESTRICTIVE FOR SELECT TO {APP}
        USING (deleted_at IS NULL)
    """)
    op.execute(f"""
        CREATE POLICY workflow_revisions_live ON workflow_revisions AS RESTRICTIVE
        FOR SELECT TO {APP} USING (EXISTS (
            SELECT 1 FROM public.workflows w WHERE w.id=workflow_revisions.workflow_id
                AND w.workspace_id=workflow_revisions.workspace_id))
    """)
    op.execute(
        f"GRANT SELECT(owner_user_id,deleted_at), UPDATE(deleted_at) ON workflows TO {AUTHORIZER}"
    )
    op.execute(f"GRANT SELECT(workflow_id), DELETE ON workflow_drafts TO {AUTHORIZER}")
    op.execute(f"""
        CREATE POLICY workflow_drafts_deletion ON workflow_drafts
        FOR DELETE TO {AUTHORIZER} USING (EXISTS (
            SELECT 1 FROM public.workflows w WHERE w.id=workflow_drafts.workflow_id
                AND w.workspace_id=workflow_drafts.workspace_id AND w.deleted_at IS NOT NULL))
    """)
    _guard(deletion=True)
    _filter_archival_transition(deletion=True)
    op.execute("""
        CREATE FUNCTION workflow_delete(target uuid, expected_version integer,
            expected_updated_at timestamptz) RETURNS text
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE actor uuid; declared uuid; scope uuid; actor_role text;
            current_row record; archived jsonb; BEGIN
            actor=NULLIF(current_setting('app.user_id',true),'')::uuid;
            declared=NULLIF(current_setting('app.workspace_id',true),'')::uuid;
            SELECT w.workspace_id INTO scope FROM public.workflows w WHERE w.id=target;
            IF actor IS NULL OR scope IS NULL OR (declared IS NOT NULL AND declared<>scope) OR
                NOT EXISTS(SELECT 1 FROM public.memberships m JOIN public.users u ON u.id=m.user_id
                    WHERE m.workspace_id=scope AND m.user_id=actor AND u.active) THEN
                RETURN 'not_found'; END IF;

            PERFORM pg_advisory_xact_lock(hashtextextended(scope::text,0));
            SELECT w.id,w.owner_user_id,w.lifecycle_state,w.lifecycle_version,w.updated_at,
                w.deleted_at INTO current_row FROM public.workflows w WHERE w.id=target
                AND w.workspace_id=scope FOR UPDATE;
            SELECT m.role INTO actor_role FROM public.memberships m JOIN public.users u
                ON u.id=m.user_id JOIN public.workspaces s ON s.id=m.workspace_id
                WHERE m.workspace_id=scope AND m.user_id=actor AND u.active
                AND s.lifecycle_state='ACTIVE';
            IF current_row.id IS NULL OR actor_role IS NULL THEN RETURN 'not_found'; END IF;
            IF actor_role NOT IN ('owner','admin') AND
                (actor_role<>'builder' OR current_row.owner_user_id<>actor) THEN
                RETURN 'permission_denied'; END IF;
            IF current_row.deleted_at IS NOT NULL THEN RETURN 'ok'; END IF;
            IF current_row.lifecycle_version IS DISTINCT FROM expected_version OR
                current_row.updated_at IS DISTINCT FROM expected_updated_at THEN
                RETURN 'conflict'; END IF;

            IF current_row.lifecycle_state='ACTIVE' THEN
                archived=public.workflow_set_lifecycle(target,expected_version,true,
                    'delete:' || gen_random_uuid()::text,
                    encode(sha256(convert_to(target::text,'UTF8')),'hex'));
                IF archived->>'status' IS DISTINCT FROM 'ok' THEN
                    RETURN archived->>'status'; END IF;
            END IF;
            UPDATE public.workflows SET deleted_at=clock_timestamp()
                WHERE id=target AND workspace_id=scope;
            DELETE FROM public.workflow_drafts WHERE workflow_id=target AND workspace_id=scope;
            RETURN 'ok';
        END $$
    """)
    signature = "workflow_delete(uuid,integer,timestamptz)"
    op.execute(f"ALTER FUNCTION {signature} OWNER TO {AUTHORIZER}")
    op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO {APP}")
    _readiness(revision)


def downgrade() -> None:
    op.execute("LOCK TABLE workflows IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS(SELECT 1 FROM workflows WHERE deleted_at IS NOT NULL) THEN
                RAISE EXCEPTION 'Cannot downgrade after permanent workflow deletion'; END IF;
        END $$
    """)
    op.execute("DROP FUNCTION workflow_delete(uuid,integer,timestamptz)")
    op.execute("DROP POLICY workflow_drafts_deletion ON workflow_drafts")
    op.execute(f"REVOKE SELECT(workflow_id), DELETE ON workflow_drafts FROM {AUTHORIZER}")
    op.execute(
        "REVOKE SELECT(owner_user_id,deleted_at), UPDATE(deleted_at) "
        f"ON workflows FROM {AUTHORIZER}"
    )
    op.execute("DROP POLICY workflow_revisions_live ON workflow_revisions")
    op.execute("DROP POLICY workflows_live ON workflows")
    _filter_archival_transition(deletion=False)
    _guard(deletion=False)
    op.drop_constraint("ck_workflows_deleted", "workflows", type_="check")
    op.drop_column("workflows", "deleted_at")
    _readiness(down_revision or "")
