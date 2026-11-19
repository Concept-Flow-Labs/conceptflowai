"""Scoped operator erasure, independently authenticated replay and retained tombstones.

Revision ID: 0014_workspace_purge
Revises: 0013_notifications
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0014_workspace_purge"
down_revision: str | None = "0013_notifications"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OPERATOR = "conceptflowai_purge_operator"
HELPER = "conceptflowai_purge_authorizer"
# Dependency order also avoids SET NULL updates of fenced input receipts.
CONTENT = (
    "source_import_job_files",
    "source_import_files",
    "source_import_jobs",
    "source_connections",
    "connection_request_windows",
    "connection_workspace_capacity",
    "notification_reads",
    "delivery_events",
    "delivery_attempts",
    "delivery_approvals",
    "delivery_effects",
    "delivery_standing_authorizations",
    "delivery_recipient_bindings",
    "delivery_quota_windows",
    "delivery_workspace_quota_windows",
    "planning_payloads",
    "planning_attempts",
    "planning_jobs",
    "planning_budget_windows",
    "run_input_assignments",
    "schedule_occurrences",
    "schedule_bindings",
    "input_items",
    "input_collections",
    "artifact_references",
    "artifacts",
    "runtime_outbox",
    "step_attempts",
    "run_steps",
    "run_events",
    "runs",
    "runtime_workspace_capacity",
    "workflow_drafts",
    "workflows",
    "workflow_revisions",
    "memberships",
    "workspaces",
)


def upgrade() -> None:
    _roles()
    op.execute("""
CREATE TABLE workspace_purge_claims (
	id UUID NOT NULL, 
	workspace_id UUID NOT NULL, 
	generation UUID NOT NULL, 
	requested_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	not_before TIMESTAMP WITH TIME ZONE NOT NULL, 
	origin VARCHAR(16) NOT NULL, 
	state VARCHAR(16) NOT NULL, 
	phase VARCHAR(32) NOT NULL, 
	state_version INTEGER NOT NULL, 
	lease_token UUID, 
	lease_expires_at TIMESTAMP WITH TIME ZONE, 
	lease_epoch INTEGER NOT NULL, 
	journal_entry_hash VARCHAR(64) NOT NULL, 
	journal_sequence INTEGER NOT NULL, 
	journal_key_id VARCHAR(100) NOT NULL, 
	watermark_sequence INTEGER NOT NULL, 
	watermark_hash VARCHAR(64) NOT NULL, 
	storage_writers_drained_at TIMESTAMP WITH TIME ZONE, 
	provider_calls_drained_at TIMESTAMP WITH TIME ZONE, 
	objects_verified_at TIMESTAMP WITH TIME ZONE, 
	content_deleted_at TIMESTAMP WITH TIME ZONE, 
	completed_at TIMESTAMP WITH TIME ZONE, 
	error_code VARCHAR(64), 
	PRIMARY KEY (id), 
	CONSTRAINT uq_workspace_purge_scope UNIQUE (workspace_id), 
	CONSTRAINT uq_workspace_purge_generation UNIQUE (generation), 
	CONSTRAINT ck_workspace_purge_stage CHECK (state IN ('FENCED','PURGING','COMPLETED',
            'NEEDS_ATTENTION') AND phase IN ('AWAITING_OPERATOR','OBJECTS','CONTENT','VERIFY',
            'COMPLETE') AND state_version>=1 AND lease_epoch>=0 AND origin IN ('REQUEST',
            'REPLAY')), 
	CONSTRAINT ck_workspace_purge_lease CHECK ((lease_token IS NULL AND lease_expires_at IS NULL) OR
            (lease_token IS NOT NULL AND lease_expires_at IS NOT NULL AND state='PURGING')), 
	CONSTRAINT ck_workspace_purge_journal CHECK (journal_entry_hash ~ '^[0-9a-f]{64}$' AND
            journal_sequence>=1 AND watermark_sequence>=journal_sequence AND watermark_hash ~
            '^[0-9a-f]{64}$' AND char_length(journal_key_id) BETWEEN 1 AND 100 AND
            not_before>=requested_at)
)
    """)
    _permissions()
    _authority_functions()
    _plan_function()
    _admission_functions()
    _progress_functions()
    _guards()
    _owner_projection()


def _roles() -> None:
    op.execute("""
        DO $$ BEGIN
            IF (SELECT count(*) FROM pg_roles WHERE rolname IN
                ('conceptflowai_purge_operator','conceptflowai_purge_authorizer'))<>2
                OR EXISTS(SELECT 1 FROM pg_roles r WHERE rolname IN
                    ('conceptflowai_purge_operator','conceptflowai_purge_authorizer')
                    AND (rolsuper OR rolbypassrls OR rolcreatedb OR rolcreaterole OR rolreplication
                        OR rolinherit OR rolcanlogin<>(rolname='conceptflowai_purge_operator')))
                OR EXISTS(SELECT 1 FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.member
                    WHERE r.rolname IN ('conceptflowai_purge_operator',
            'conceptflowai_purge_authorizer'))
                THEN RAISE EXCEPTION 'Provision restricted purge principals before migration';
            END IF;
        END $$
    """)
    op.execute(f"GRANT USAGE ON SCHEMA public TO {OPERATOR},{HELPER}")
    _install(
        "operations_purge_clock()",
        """
        CREATE FUNCTION operations_purge_clock() RETURNS timestamptz
        LANGUAGE sql VOLATILE SET search_path=pg_catalog AS $$ SELECT clock_timestamp() $$
    """,
    )


def _install(signature: str, sql: str, *, public_operator: bool = False) -> None:
    op.execute(sql)
    op.execute(f"ALTER FUNCTION {signature} OWNER TO {HELPER}")
    op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
    if public_operator:
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO {OPERATOR}")


def _permissions() -> None:
    op.execute("ALTER TABLE workspace_purge_claims ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE workspace_purge_claims FORCE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON workspace_purge_claims FROM PUBLIC")
    op.execute(f"GRANT SELECT,INSERT,UPDATE ON workspace_purge_claims TO {HELPER}")
    op.execute(
        "CREATE POLICY workspace_purge_claims_authorizer ON workspace_purge_claims "
        f"FOR ALL TO {HELPER} USING(true) WITH CHECK(true)"
    )
    op.execute(
        "GRANT "
        "SELECT(id,workspace_id,owner_user_id,generation,state,phase,state_version,requested_at,"
        f"not_before),UPDATE(state,phase,state_version) ON workspace_deletion_jobs TO {HELPER}"
    )
    op.execute(
        "CREATE POLICY workspace_deletion_purge_read ON workspace_deletion_jobs "
        f"FOR SELECT TO {HELPER} USING(true)"
    )
    op.execute(
        "CREATE POLICY workspace_deletion_purge_advance ON workspace_deletion_jobs "
        f"FOR UPDATE TO {HELPER} USING(true) WITH CHECK(true)"
    )
    for table in CONTENT:
        column = "id" if table == "workspaces" else "workspace_id"
        extra = ",lifecycle_state,lifecycle_version" if table == "workspaces" else ""
        op.execute(f"GRANT SELECT({column}{extra}),DELETE ON {table} TO {HELPER}")
        op.execute(
            f"CREATE POLICY {table}_purge_metadata ON {table} FOR SELECT TO {HELPER} USING(true)"
        )
        # Installed after the proof function exists, below.
    for table, columns in (
        ("run_steps", "lease_expires_at,hard_deadline_at"),
        ("planning_jobs", "lease_expires_at,hard_deadline_at"),
        ("delivery_effects", "state,lease_expires_at,hard_deadline_at"),
        ("artifacts", "lease_expires_at"),
        ("source_import_jobs", "lease_expires_at"),
    ):
        op.execute(f"GRANT SELECT({columns}) ON {table} TO {HELPER}")
    op.execute(f"GRANT UPDATE(lifecycle_state,lifecycle_version) ON workspaces TO {HELPER}")
    op.execute(
        f"CREATE POLICY workspaces_purge_replay_fence ON workspaces FOR UPDATE TO {HELPER} "
        "USING(true) WITH CHECK(lifecycle_state='DELETING')"
    )


def _authority_functions() -> None:
    _install(
        "operations_purge_authorized(uuid)",
        """
        CREATE FUNCTION operations_purge_authorized(scope uuid) RETURNS boolean
        LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path=pg_catalog AS $$
            SELECT session_user='conceptflowai_purge_operator' AND EXISTS(
                SELECT 1 FROM public.workspace_purge_claims c WHERE c.workspace_id=scope
                    AND c.id=NULLIF(current_setting('operations.purge_job',true),'')::uuid
                    AND c.lease_token=NULLIF(current_setting('operations.purge_token',true),
            '')::uuid
                    AND c.lease_expires_at>public.operations_purge_clock() AND c.state='PURGING'
                    AND c.phase='CONTENT' AND c.storage_writers_drained_at IS NOT NULL
                    AND c.provider_calls_drained_at IS NOT NULL AND c.objects_verified_at IS NOT
            NULL)
        $$
    """,
    )
    _install(
        "operations_purge_lock(uuid,uuid)",
        """
        CREATE FUNCTION operations_purge_lock(job uuid, expected_generation uuid) RETURNS uuid
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE scope uuid; actual_generation uuid; BEGIN
            IF session_user<>'conceptflowai_purge_operator' THEN
                RAISE EXCEPTION 'PURGE_PRINCIPAL_INVALID' USING ERRCODE='42501'; END IF;
            SELECT workspace_id,generation INTO scope,actual_generation
                FROM public.workspace_purge_claims WHERE id=job;
            IF scope IS NULL THEN
                SELECT workspace_id,generation INTO scope,actual_generation
                    FROM public.workspace_deletion_jobs WHERE id=job;
            END IF;
            IF scope IS NULL OR actual_generation IS DISTINCT FROM expected_generation THEN
                RAISE EXCEPTION 'PURGE_SCOPE_NOT_FOUND' USING ERRCODE='P0002'; END IF;
            PERFORM pg_advisory_xact_lock(hashtextextended('connection-identity-authority-v1',0));
            PERFORM pg_advisory_xact_lock(hashtextextended(scope::text,0));
            RETURN scope;
        END $$
    """,
    )
    _install(
        "operations_purge_current(uuid,uuid)",
        """
        CREATE FUNCTION operations_purge_current(job uuid,token uuid) RETURNS
            public.workspace_purge_claims
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE c public.workspace_purge_claims; BEGIN
            SELECT generation INTO c.generation FROM public.workspace_purge_claims WHERE id=job;
            PERFORM public.operations_purge_lock(job,c.generation);
            SELECT * INTO c FROM public.workspace_purge_claims WHERE id=job FOR UPDATE;
            IF c.id IS NULL OR c.lease_token IS DISTINCT FROM token
                OR c.lease_expires_at<=public.operations_purge_clock() OR c.state<>'PURGING' THEN
                RAISE EXCEPTION 'PURGE_LEASE_LOST' USING ERRCODE='40001'; END IF;
            PERFORM set_config('operations.purge_job',job::text,true);
            PERFORM set_config('operations.purge_token',token::text,true);
            RETURN c;
        END $$
    """,
    )
    for table in CONTENT:
        column = "id" if table == "workspaces" else "workspace_id"
        op.execute(
            f"CREATE POLICY {table}_purge_delete ON {table} FOR DELETE TO {HELPER} "
            f"USING(operations_purge_authorized({column}))"
        )


def _plan_function() -> None:
    counts = ",".join(
        f"'{table}',(SELECT count(*) FROM public.{table} "
        f"WHERE {'id' if table == 'workspaces' else 'workspace_id'}=scope)"
        for table in CONTENT
    )
    op.execute(
        """
        CREATE FUNCTION operations_purge_plan(job uuid, expected_generation uuid) RETURNS jsonb
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE scope uuid; details record; leases bigint; uncertain bigint; blockers
            jsonb='[]'::jsonb;
            result jsonb; present boolean; BEGIN
            scope=public.operations_purge_lock(job,expected_generation);
            SELECT id,workspace_id,generation,state,phase,state_version,requested_at,not_before
                INTO details FROM public.workspace_purge_claims WHERE id=job;
            IF NOT FOUND THEN
                SELECT id,workspace_id,generation,state,phase,state_version,requested_at,not_before
                    INTO details FROM public.workspace_deletion_jobs WHERE id=job;
            END IF;
            SELECT EXISTS(SELECT 1 FROM public.workspaces WHERE id=scope) INTO present;
            SELECT (SELECT count(*) FROM public.run_steps WHERE workspace_id=scope AND
                    GREATEST(lease_expires_at,hard_deadline_at)>public.operations_purge_clock())+
                (SELECT count(*) FROM public.planning_jobs WHERE workspace_id=scope AND
                    GREATEST(lease_expires_at,hard_deadline_at)>public.operations_purge_clock())+
                (SELECT count(*) FROM public.delivery_effects WHERE workspace_id=scope AND
                    GREATEST(lease_expires_at,hard_deadline_at)>public.operations_purge_clock())+
                (SELECT count(*) FROM public.artifacts WHERE workspace_id=scope AND
                    lease_expires_at>public.operations_purge_clock())+
                (SELECT count(*) FROM public.source_import_jobs WHERE workspace_id=scope AND
                    lease_expires_at>public.operations_purge_clock()) INTO leases;
            SELECT count(*) INTO uncertain FROM public.delivery_effects WHERE workspace_id=scope
                AND state IN ('DISPATCHING','INDETERMINATE');
            IF details.not_before>public.operations_purge_clock() THEN
            blockers=blockers||'"DRAIN_WINDOW_OPEN"'::jsonb; END IF;
            IF leases>0 THEN blockers=blockers||'"ACTIVE_LEASES"'::jsonb; END IF;
            IF EXISTS(SELECT 1 FROM public.workspaces WHERE id=scope AND
            lifecycle_state<>'DELETING')
                THEN blockers=blockers||'"WORKSPACE_NOT_FENCED"'::jsonb; END IF;
            result=jsonb_build_object('id',details.id,'workspace_id',scope,
                'generation',details.generation,'state',details.state,'phase',details.phase,
                'state_version',details.state_version,'requested_at',details.requested_at,
                'not_before',details.not_before,'record_counts',jsonb_build_object(__COUNTS__),
                'active_leases',leases,'uncertain_effects',uncertain,'workspace_present',present,
                'blockers',blockers,'storage_writers_drained_required',true,
                'provider_calls_drained_required',true);
            RETURN result||jsonb_build_object('plan_hash',encode(sha256(convert_to(result::text,
            'UTF8')),'hex'));
        END $$
    """.replace("__COUNTS__", counts)
    )
    op.execute(f"ALTER FUNCTION operations_purge_plan(uuid,uuid) OWNER TO {HELPER}")
    op.execute("REVOKE ALL ON FUNCTION operations_purge_plan(uuid,uuid) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION operations_purge_plan(uuid,uuid) TO {OPERATOR}")


def _admission_functions() -> None:
    _install(
        "operations_purge_journal(jsonb)",
        """
        CREATE FUNCTION operations_purge_journal(e jsonb) RETURNS void
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN
            IF jsonb_typeof(e)<>'object' OR NOT e ?& ARRAY['workspace_id','id','generation',
                'requested_at','entry_hash','entry_sequence','key_id','watermark_sequence',
            'watermark_hash']
                OR (e->>'entry_hash') !~ '^[0-9a-f]{64}$'
                OR (e->>'watermark_hash') !~ '^[0-9a-f]{64}$'
                OR (e->>'entry_sequence')::integer<1
                OR (e->>'watermark_sequence')::integer<(e->>'entry_sequence')::integer
                OR (e->>'key_id') !~ '^[A-Za-z0-9._-]{1,100}$'
                OR (e->>'workspace_id')::uuid IS NULL OR (e->>'id')::uuid IS NULL
                OR (e->>'generation')::uuid IS NULL OR (e->>'requested_at')::timestamptz IS NULL
            THEN
                RAISE EXCEPTION 'PURGE_JOURNAL_INVALID' USING ERRCODE='22023'; END IF;
        END $$
    """,
    )
    _install(
        "operations_purge_view(public.workspace_purge_claims)",
        """
        CREATE FUNCTION operations_purge_view(c public.workspace_purge_claims) RETURNS jsonb
        LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
            SELECT jsonb_build_object('id',c.id,'workspace_id',c.workspace_id,'generation',
            c.generation,
                'state',c.state,'phase',c.phase,'state_version',c.state_version,
                'lease_token',c.lease_token,'lease_expires_at',c.lease_expires_at)
        $$
    """,
    )
    _install(
        "operations_purge_mirror(public.workspace_purge_claims)",
        """
        CREATE FUNCTION operations_purge_mirror(c public.workspace_purge_claims) RETURNS void
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN
            UPDATE public.workspace_deletion_jobs SET state=c.state,phase=c.phase,
                state_version=state_version+1 WHERE id=c.id AND workspace_id=c.workspace_id
                    AND generation=c.generation
                    AND requested_at=c.requested_at AND state<>'COMPLETED';
        END $$
    """,
    )
    _install(
        "operations_purge_replay(jsonb)",
        """
        CREATE FUNCTION operations_purge_replay(e jsonb) RETURNS jsonb
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE c public.workspace_purge_claims; j record; scope uuid; job uuid; g uuid; BEGIN
            IF session_user<>'conceptflowai_purge_operator' THEN
                RAISE EXCEPTION 'PURGE_PRINCIPAL_INVALID' USING ERRCODE='42501'; END IF;
            PERFORM public.operations_purge_journal(e);
            scope=(e->>'workspace_id')::uuid; job=(e->>'id')::uuid; g=(e->>'generation')::uuid;
            PERFORM pg_advisory_xact_lock(hashtextextended('connection-identity-authority-v1',0));
            PERFORM pg_advisory_xact_lock(hashtextextended(scope::text,0));
            PERFORM set_config('operations.purge_replay',job::text,true);
            IF EXISTS(SELECT 1 FROM public.workspace_deletion_jobs WHERE id=job
                AND (workspace_id<>scope OR generation<>g
                    OR requested_at<>(e->>'requested_at')::timestamptz)) THEN
                RAISE EXCEPTION 'PURGE_JOURNAL_SCOPE_CONFLICT' USING ERRCODE='40001'; END IF;
            SELECT id,workspace_id,generation,requested_at,not_before INTO j
                FROM public.workspace_deletion_jobs WHERE workspace_id=scope;
            IF FOUND AND (j.id<>job OR j.generation<>g
                OR j.requested_at<>(e->>'requested_at')::timestamptz) THEN
                RAISE EXCEPTION 'PURGE_JOURNAL_SCOPE_CONFLICT' USING ERRCODE='40001'; END IF;
            SELECT * INTO c FROM public.workspace_purge_claims WHERE workspace_id=scope FOR UPDATE;
            IF FOUND THEN
                IF c.id<>job OR c.generation<>g OR c.requested_at<>(e->>'requested_at')::timestamptz
                    OR c.journal_entry_hash<>e->>'entry_hash'
                    OR c.journal_sequence<>(e->>'entry_sequence')::integer
                    OR c.journal_key_id<>e->>'key_id'
                    OR c.watermark_sequence>(e->>'watermark_sequence')::integer
                    OR (c.watermark_sequence=(e->>'watermark_sequence')::integer
                        AND c.watermark_hash<>e->>'watermark_hash') THEN
                    RAISE EXCEPTION 'PURGE_JOURNAL_SCOPE_CONFLICT' USING ERRCODE='40001'; END IF;
                IF c.lease_expires_at>public.operations_purge_clock() THEN
                    RAISE EXCEPTION 'PURGE_LEASE_ACTIVE' USING ERRCODE='40001'; END IF;
                IF c.state='FENCED' AND c.phase='AWAITING_OPERATOR'
                    AND c.watermark_sequence=(e->>'watermark_sequence')::integer
                    AND c.watermark_hash=e->>'watermark_hash' AND NOT EXISTS(
                        SELECT 1 FROM public.workspaces WHERE id=scope
                        AND lifecycle_state='ACTIVE') THEN
                    RETURN public.operations_purge_plan(job,g);
                END IF;
                UPDATE public.workspace_purge_claims SET state='FENCED',phase='AWAITING_OPERATOR',
                    state_version=state_version+1,lease_token=NULL,lease_expires_at=NULL,
                    watermark_sequence=(e->>'watermark_sequence')::integer,
                    watermark_hash=e->>'watermark_hash',not_before=GREATEST(not_before,
            public.operations_purge_clock()+interval '300 seconds'),
                    storage_writers_drained_at=NULL,provider_calls_drained_at=NULL,
                    objects_verified_at=NULL,error_code=NULL WHERE id=job RETURNING * INTO c;
            ELSE
                INSERT INTO public.workspace_purge_claims(id,workspace_id,generation,requested_at,
                    not_before,origin,state,phase,state_version,lease_epoch,journal_entry_hash,
                    journal_sequence,journal_key_id,watermark_sequence,watermark_hash)
                VALUES(job,scope,g,(e->>'requested_at')::timestamptz,
                    GREATEST(COALESCE(j.not_before,public.operations_purge_clock()),
            public.operations_purge_clock()+interval '300 seconds'),
                    'REPLAY','FENCED','AWAITING_OPERATOR',1,0,e->>'entry_hash',
                    (e->>'entry_sequence')::integer,e->>'key_id',
            (e->>'watermark_sequence')::integer,
                    e->>'watermark_hash') RETURNING * INTO c;
            END IF;
            PERFORM set_config('operations.purge_replay',job::text,true);
            UPDATE public.workspaces SET lifecycle_state='DELETING',
            lifecycle_version=lifecycle_version+1
                WHERE id=scope AND lifecycle_state='ACTIVE';
            RETURN public.operations_purge_plan(job,g);
        END $$
    """,
        public_operator=True,
    )
    _install(
        "operations_purge_claim(uuid,uuid,integer,text,jsonb,boolean,boolean,integer,uuid)",
        """
        CREATE FUNCTION operations_purge_claim(job uuid,g uuid,version integer,reviewed_hash text,
            e jsonb,writers_drained boolean,providers_drained boolean,seconds integer,token uuid)
        RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE c public.workspace_purge_claims; p jsonb; BEGIN
            PERFORM public.operations_purge_journal(e);
            p=public.operations_purge_plan(job,g);
            IF version IS DISTINCT FROM (p->>'state_version')::integer
                OR reviewed_hash IS DISTINCT FROM p->>'plan_hash'
                OR p->'blockers'<>'[]'::jsonb OR writers_drained IS DISTINCT FROM true
                OR providers_drained IS DISTINCT FROM true OR seconds IS NULL OR seconds NOT
            BETWEEN 30 AND 120
                OR token IS NULL OR p->>'state'='COMPLETED'
                OR (e->>'id')::uuid<>job OR (e->>'generation')::uuid<>g
                OR e->>'workspace_id'<>p->>'workspace_id'
                OR (e->>'requested_at')::timestamptz<>(p->>'requested_at')::timestamptz THEN
                RAISE EXCEPTION 'PURGE_PLAN_CONFLICT' USING ERRCODE='40001'; END IF;
            SELECT * INTO c FROM public.workspace_purge_claims WHERE id=job FOR UPDATE;
            IF FOUND THEN
                IF c.lease_expires_at>public.operations_purge_clock() THEN
                    RAISE EXCEPTION 'PURGE_LEASE_ACTIVE' USING ERRCODE='40001'; END IF;
                IF c.journal_entry_hash<>e->>'entry_hash' OR c.journal_key_id<>e->>'key_id'
                    OR c.journal_sequence<>(e->>'entry_sequence')::integer
                    OR c.watermark_sequence>(e->>'watermark_sequence')::integer
                    OR (c.watermark_sequence=(e->>'watermark_sequence')::integer
                        AND c.watermark_hash<>e->>'watermark_hash') THEN
                    RAISE EXCEPTION 'PURGE_JOURNAL_SCOPE_CONFLICT' USING ERRCODE='40001'; END IF;
                UPDATE public.workspace_purge_claims SET state='PURGING',phase='OBJECTS',
                    state_version=state_version+1,lease_epoch=lease_epoch+1,lease_token=token,
                    lease_expires_at=public.operations_purge_clock()+make_interval(secs=>seconds),
                    watermark_sequence=(e->>'watermark_sequence')::integer,
            watermark_hash=e->>'watermark_hash',
                    storage_writers_drained_at=public.operations_purge_clock(),
            provider_calls_drained_at=public.operations_purge_clock(),
                    objects_verified_at=NULL,error_code=NULL WHERE id=job RETURNING * INTO c;
            ELSE
                INSERT INTO public.workspace_purge_claims(id,workspace_id,generation,requested_at,
                    not_before,origin,state,phase,state_version,lease_token,lease_expires_at,
            lease_epoch,
                    journal_entry_hash,journal_sequence,journal_key_id,watermark_sequence,
            watermark_hash,
                    storage_writers_drained_at,provider_calls_drained_at)
                VALUES(job,(p->>'workspace_id')::uuid,g,(p->>'requested_at')::timestamptz,
                    (p->>'not_before')::timestamptz,'REQUEST','PURGING','OBJECTS',version+1,token,
                    public.operations_purge_clock()+make_interval(secs=>seconds),1,e->>'entry_hash',
                    (e->>'entry_sequence')::integer,e->>'key_id',
            (e->>'watermark_sequence')::integer,
                    e->>'watermark_hash',public.operations_purge_clock(),
            public.operations_purge_clock()) RETURNING * INTO c;
            END IF;
            PERFORM public.operations_purge_mirror(c);
            RETURN public.operations_purge_view(c);
        END $$
    """,
        public_operator=True,
    )


def _progress_functions() -> None:
    _install(
        "operations_purge_heartbeat(uuid,uuid,integer)",
        """
        CREATE FUNCTION operations_purge_heartbeat(job uuid,token uuid,seconds integer) RETURNS
            jsonb
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE c public.workspace_purge_claims; BEGIN
            c=public.operations_purge_current(job,token);
            IF seconds IS NULL OR seconds NOT BETWEEN 30 AND 120 THEN
                RAISE EXCEPTION 'PURGE_INPUT_INVALID' USING ERRCODE='22023'; END IF;
            UPDATE public.workspace_purge_claims SET
            lease_expires_at=public.operations_purge_clock()+make_interval(secs=>seconds)
                WHERE id=job RETURNING * INTO c;
            RETURN public.operations_purge_view(c);
        END $$
    """,
        public_operator=True,
    )
    _install(
        "operations_purge_objects_verified(uuid,uuid)",
        """
        CREATE FUNCTION operations_purge_objects_verified(job uuid,token uuid) RETURNS jsonb
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE c public.workspace_purge_claims; BEGIN
            c=public.operations_purge_current(job,token);
            IF c.phase<>'OBJECTS' THEN
                RAISE EXCEPTION 'PURGE_PHASE_CONFLICT' USING ERRCODE='40001'; END IF;
            UPDATE public.workspace_purge_claims SET phase='CONTENT',state_version=state_version+1,
                objects_verified_at=public.operations_purge_clock() WHERE id=job RETURNING * INTO c;
            PERFORM public.operations_purge_mirror(c);
            RETURN public.operations_purge_view(c);
        END $$
    """,
        public_operator=True,
    )
    deletes = "\n".join(
        f"DELETE FROM public.{table} WHERE "
        f"{'id' if table == 'workspaces' else 'workspace_id'}=c.workspace_id;"
        for table in CONTENT
    )
    remains = " OR ".join(
        f"EXISTS(SELECT 1 FROM public.{table} WHERE "
        f"{'id' if table == 'workspaces' else 'workspace_id'}=c.workspace_id)"
        for table in CONTENT
    )
    _install(
        "operations_purge_delete_content(uuid,uuid)",
        """
        CREATE FUNCTION operations_purge_delete_content(job uuid,token uuid) RETURNS jsonb
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE c public.workspace_purge_claims; p jsonb; BEGIN
            c=public.operations_purge_current(job,token);
            IF c.phase<>'CONTENT' OR NOT public.operations_purge_authorized(c.workspace_id) THEN
                RAISE EXCEPTION 'PURGE_PHASE_CONFLICT' USING ERRCODE='40001'; END IF;
            p=public.operations_purge_plan(job,c.generation);
            IF p->'blockers'<>'[]'::jsonb THEN
                RAISE EXCEPTION 'PURGE_DRAIN_REQUIRED' USING ERRCODE='40001'; END IF;
            __DELETES__
            IF __REMAINS__ THEN
                RAISE EXCEPTION 'PURGE_CONTENT_REMAINS' USING ERRCODE='40001'; END IF;
            UPDATE public.workspace_purge_claims SET phase='VERIFY',state_version=state_version+1,
                content_deleted_at=public.operations_purge_clock() WHERE id=job RETURNING * INTO c;
            PERFORM public.operations_purge_mirror(c);
            RETURN public.operations_purge_view(c);
        END $$
    """.replace("__DELETES__", deletes).replace("__REMAINS__", remains),
        public_operator=True,
    )
    _install(
        "operations_purge_complete(uuid,uuid)",
        """
        CREATE FUNCTION operations_purge_complete(job uuid,token uuid) RETURNS jsonb
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE c public.workspace_purge_claims; BEGIN
            c=public.operations_purge_current(job,token);
            IF c.phase<>'VERIFY' OR c.content_deleted_at IS NULL OR __REMAINS__ THEN
                RAISE EXCEPTION 'PURGE_VERIFICATION_REQUIRED' USING ERRCODE='40001'; END IF;
            UPDATE public.workspace_purge_claims SET state='COMPLETED',phase='COMPLETE',
                state_version=state_version+1,completed_at=public.operations_purge_clock(),
                objects_verified_at=public.operations_purge_clock(),lease_token=NULL,
            lease_expires_at=NULL,error_code=NULL
                WHERE id=job RETURNING * INTO c;
            PERFORM public.operations_purge_mirror(c);
            RETURN public.operations_purge_view(c);
        END $$
    """.replace("__REMAINS__", remains),
        public_operator=True,
    )
    _install(
        "operations_purge_abandon(uuid,uuid,text)",
        """
        CREATE FUNCTION operations_purge_abandon(job uuid,token uuid,code text) RETURNS jsonb
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE c public.workspace_purge_claims; BEGIN
            c=public.operations_purge_current(job,token);
            IF code IS NULL OR code !~ '^[A-Z][A-Z0-9_]{0,63}$' THEN
                RAISE EXCEPTION 'PURGE_INPUT_INVALID' USING ERRCODE='22023'; END IF;
            UPDATE public.workspace_purge_claims SET state='NEEDS_ATTENTION',
            state_version=state_version+1,
                error_code=code,lease_token=NULL,lease_expires_at=NULL WHERE id=job RETURNING *
            INTO c;
            PERFORM public.operations_purge_mirror(c);
            RETURN public.operations_purge_view(c);
        END $$
    """,
        public_operator=True,
    )


def _guards() -> None:
    _install(
        "operations_purge_replay_authorized(uuid)",
        """
        CREATE FUNCTION operations_purge_replay_authorized(scope uuid) RETURNS boolean
        LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path=pg_catalog AS $$
            SELECT session_user='conceptflowai_purge_operator' AND EXISTS(
                SELECT 1 FROM public.workspace_purge_claims WHERE workspace_id=scope
                    AND id=NULLIF(current_setting('operations.purge_replay',true),'')::uuid
                    AND state='FENCED' AND phase='AWAITING_OPERATOR')
        $$
    """,
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION operations_purge_replay_authorized(uuid) TO conceptflowai_app"
    )
    # Preserve the original monotonic owner fence; add only the execute-only
    # operator's independently verified replay permit for a pre-intent backup.
    op.execute("""
        CREATE OR REPLACE FUNCTION workspace_lifecycle_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN
            IF (to_jsonb(NEW)-ARRAY['lifecycle_state','lifecycle_version']) IS DISTINCT FROM
                (to_jsonb(OLD)-ARRAY['lifecycle_state','lifecycle_version']) OR
                OLD.lifecycle_state<>'ACTIVE' OR NEW.lifecycle_state<>'DELETING'
                OR NEW.lifecycle_version<>OLD.lifecycle_version+1 OR NOT (
                    EXISTS(SELECT 1 FROM public.workspace_deletion_jobs j WHERE
            j.workspace_id=OLD.id
                        AND j.owner_user_id=OLD.owner_user_id AND j.state='FENCED') OR
                    public.operations_purge_replay_authorized(OLD.id)) THEN
                RAISE EXCEPTION 'Workspace lifecycle is monotonic and requires deletion intent'
                    USING ERRCODE='42501'; END IF;
            RETURN NEW;
        END $$
    """)
    _install(
        "operations_purge_scope_guard()",
        """
        CREATE FUNCTION operations_purge_scope_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN
            IF TG_OP='DELETE' THEN
                RAISE EXCEPTION 'Erasure scopes are retained' USING ERRCODE='42501'; END IF;
            IF current_user<>'conceptflowai_purge_authorizer'
                OR session_user<>'conceptflowai_purge_operator' THEN
                RAISE EXCEPTION 'PURGE_PRINCIPAL_INVALID' USING ERRCODE='42501'; END IF;
            IF TG_OP='INSERT' THEN RETURN NEW; END IF;
            IF ROW(NEW.id,NEW.workspace_id,NEW.generation,NEW.requested_at,NEW.origin,
                NEW.journal_entry_hash,NEW.journal_sequence,NEW.journal_key_id) IS DISTINCT FROM
                ROW(OLD.id,OLD.workspace_id,OLD.generation,OLD.requested_at,OLD.origin,
                OLD.journal_entry_hash,OLD.journal_sequence,OLD.journal_key_id)
                OR NEW.not_before<OLD.not_before OR NEW.watermark_sequence<OLD.watermark_sequence
                OR (NEW.watermark_sequence=OLD.watermark_sequence AND
            NEW.watermark_hash<>OLD.watermark_hash)
                OR NEW.lease_epoch<OLD.lease_epoch OR NEW.lease_epoch>OLD.lease_epoch+1 THEN
                RAISE EXCEPTION 'Purge scope and journal evidence are immutable' USING
            ERRCODE='42501'; END IF;
            IF (to_jsonb(NEW)-'lease_expires_at')=(to_jsonb(OLD)-'lease_expires_at') THEN
                IF OLD.state<>'PURGING' OR OLD.lease_expires_at<=public.operations_purge_clock()
                    OR NEW.lease_expires_at>public.operations_purge_clock()+interval
            '120 seconds' THEN
                    RAISE EXCEPTION 'PURGE_LEASE_LOST' USING ERRCODE='40001'; END IF;
                RETURN NEW;
            END IF;
            IF NEW.state_version<>OLD.state_version+1 THEN
                RAISE EXCEPTION 'PURGE_VERSION_CONFLICT' USING ERRCODE='40001'; END IF;
            IF OLD.state='COMPLETED' AND NOT (NEW.state='FENCED' AND
                current_setting('operations.purge_replay',true)=OLD.id::text) THEN
                RAISE EXCEPTION 'Completed purge permits only authenticated replay' USING
            ERRCODE='42501'; END IF;
            RETURN NEW;
        END $$
    """,
    )
    op.execute(
        "CREATE TRIGGER operations_purge_scope_guard BEFORE INSERT OR UPDATE OR DELETE "
        "ON workspace_purge_claims FOR EACH ROW EXECUTE FUNCTION operations_purge_scope_guard()"
    )
    _install(
        "operations_purge_delete_guard()",
        """
        CREATE FUNCTION operations_purge_delete_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$
        DECLARE scope uuid; BEGIN
            IF current_user='conceptflowai_purge_authorizer' THEN
                IF TG_TABLE_NAME='workspaces' THEN scope=OLD.id; ELSE scope=OLD.workspace_id; END
            IF;
                IF NOT public.operations_purge_authorized(scope) THEN
                    RAISE EXCEPTION 'PURGE_SCOPE_REQUIRED' USING ERRCODE='42501'; END IF;
            END IF;
            RETURN OLD;
        END $$
    """,
    )
    for table in CONTENT:
        op.execute(
            f"CREATE TRIGGER operations_purge_delete_guard BEFORE DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION operations_purge_delete_guard()"
        )


def _owner_projection() -> None:
    op.execute(
        "GRANT SELECT(workspace_id) ON notification_reads TO conceptflowai_operations_authorizer"
    )
    op.execute(
        "CREATE POLICY notification_reads_operations_projection ON notification_reads "
        "FOR SELECT TO conceptflowai_operations_authorizer USING(true)"
    )
    _replace_owner_plan(include_notifications=True)


def _replace_owner_plan(*, include_notifications: bool) -> None:
    existing = (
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
    tables: tuple[str, ...] = (
        *existing,
        "source_connections",
        "source_import_jobs",
        "source_import_files",
        "source_import_job_files",
        "connection_request_windows",
        "connection_workspace_capacity",
    )
    if include_notifications:
        tables = (*tables, "notification_reads")
    counts = ",".join(
        f"'{table}',(SELECT count(*) FROM public.{table} WHERE workspace_id=scope)"
        for table in tables
    )
    imports = (
        ",'source_import_jobs',(SELECT count(*) FROM public.source_import_jobs "
        "WHERE workspace_id=scope AND state IN ('QUEUED','RUNNING','WAITING_SCAN','FINALIZING'))"
    )
    deadline = (
        ",(SELECT max(lease_expires_at) FROM public.source_import_jobs WHERE workspace_id=scope)"
    )
    op.execute(f"""
        CREATE OR REPLACE FUNCTION operations_workspace_plan(scope uuid) RETURNS jsonb
        LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$ BEGIN
            IF NOT EXISTS(SELECT 1 FROM public.workspaces w JOIN public.memberships m
                ON m.workspace_id=w.id AND m.user_id=w.owner_user_id JOIN public.users u ON
            u.id=m.user_id
                WHERE w.id=scope AND w.owner_user_id=NULLIF(current_setting('app.user_id',true),
            '')::uuid
                AND m.role='owner' AND u.active) THEN RETURN NULL; END IF;
            RETURN jsonb_build_object('record_counts',jsonb_build_object({counts}),
                'active_work',jsonb_build_object(
                    'runs',(SELECT count(*) FROM public.runs WHERE workspace_id=scope AND state
            IN ('QUEUED','RUNNING','CANCEL_REQUESTED')),
                    'planning_jobs',(SELECT count(*) FROM public.planning_jobs WHERE
            workspace_id=scope AND state IN ('QUEUED','RUNNING')),
                    'delivery_effects',(SELECT count(*) FROM public.delivery_effects WHERE
            workspace_id=scope AND state IN ('AWAITING_APPROVAL','READY','DISPATCHING',
            'INDETERMINATE')),
                    'artifact_scans',(SELECT count(*) FROM public.artifacts WHERE
            workspace_id=scope AND state IN ('SCAN_PENDING','SCANNING')),
                    'schedules',(SELECT count(*) FROM public.schedule_bindings WHERE
            workspace_id=scope AND state='ACTIVE'),
                    'reserved_inputs',(SELECT count(*) FROM public.input_items WHERE
            workspace_id=scope AND state='RESERVED'){imports}),
                'artifact_pin_count',(SELECT count(*) FROM public.artifact_references WHERE
            workspace_id=scope AND required_until>clock_timestamp()),
                'uncertain_effects',(SELECT count(*) FROM public.delivery_effects WHERE
            workspace_id=scope AND state IN ('DISPATCHING','INDETERMINATE')),
                'max_upload_capability_expires_at',(SELECT max(upload_expires_at) FROM
            public.artifacts WHERE workspace_id=scope AND origin='UPLOAD' AND
            upload_expires_at>clock_timestamp()),
                'max_worker_deadline_at',GREATEST(
                    (SELECT max(hard_deadline_at) FROM public.run_steps WHERE workspace_id=scope),
                    (SELECT max(hard_deadline_at) FROM public.planning_jobs WHERE
            workspace_id=scope),
                    (SELECT max(hard_deadline_at) FROM public.delivery_effects WHERE
            workspace_id=scope),
                    (SELECT max(lease_expires_at) FROM public.artifacts WHERE
            workspace_id=scope){deadline}));
        END $$
    """)


def downgrade() -> None:
    op.execute("LOCK TABLE workspace_purge_claims IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN IF EXISTS(SELECT 1 FROM workspace_purge_claims) THEN
            RAISE EXCEPTION 'Cannot downgrade retained erasure scopes' USING ERRCODE='23514';
        END IF; END $$
    """)
    _replace_owner_plan(include_notifications=False)
    op.execute("DROP POLICY notification_reads_operations_projection ON notification_reads")
    op.execute(
        "REVOKE SELECT(workspace_id) ON notification_reads FROM conceptflowai_operations_authorizer"
    )
    # Restore M11's owner-only monotonic fence before removing replay authority.
    op.execute("""
        CREATE OR REPLACE FUNCTION workspace_lifecycle_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN
            IF (to_jsonb(NEW)-ARRAY['lifecycle_state','lifecycle_version']) IS DISTINCT FROM
                (to_jsonb(OLD)-ARRAY['lifecycle_state','lifecycle_version']) OR
                OLD.lifecycle_state<>'ACTIVE' OR NEW.lifecycle_state<>'DELETING'
                OR NEW.lifecycle_version<>OLD.lifecycle_version+1 OR NOT EXISTS(
                    SELECT 1 FROM public.workspace_deletion_jobs j WHERE j.workspace_id=OLD.id
                        AND j.owner_user_id=OLD.owner_user_id AND j.state='FENCED') THEN
                RAISE EXCEPTION 'Workspace lifecycle is monotonic and requires deletion intent'
                    USING ERRCODE='42501'; END IF;
            RETURN NEW;
        END $$
    """)
    op.execute("DROP TRIGGER operations_purge_scope_guard ON workspace_purge_claims")
    for table in CONTENT:
        op.execute(f"DROP TRIGGER operations_purge_delete_guard ON {table}")
        op.execute(f"DROP POLICY {table}_purge_metadata ON {table}")
        op.execute(f"DROP POLICY {table}_purge_delete ON {table}")
        column = "id" if table == "workspaces" else "workspace_id"
        extra = ",lifecycle_state,lifecycle_version" if table == "workspaces" else ""
        op.execute(f"REVOKE SELECT({column}{extra}),DELETE ON {table} FROM {HELPER}")
    for table, columns in (
        ("run_steps", "lease_expires_at,hard_deadline_at"),
        ("planning_jobs", "lease_expires_at,hard_deadline_at"),
        ("delivery_effects", "state,lease_expires_at,hard_deadline_at"),
        ("artifacts", "lease_expires_at"),
        ("source_import_jobs", "lease_expires_at"),
    ):
        op.execute(f"REVOKE SELECT({columns}) ON {table} FROM {HELPER}")
    op.execute(f"REVOKE UPDATE(lifecycle_state,lifecycle_version) ON workspaces FROM {HELPER}")
    op.execute("DROP POLICY workspaces_purge_replay_fence ON workspaces")
    op.execute("DROP POLICY workspace_deletion_purge_read ON workspace_deletion_jobs")
    op.execute("DROP POLICY workspace_deletion_purge_advance ON workspace_deletion_jobs")
    op.execute(
        "REVOKE SELECT(id,workspace_id,owner_user_id,generation,state,phase,state_version,"
        "requested_at,not_before),UPDATE(state,phase,state_version) "
        f"ON workspace_deletion_jobs FROM {HELPER}"
    )
    for signature in (
        "operations_purge_claim(uuid,uuid,integer,text,jsonb,boolean,boolean,integer,uuid)",
        "operations_purge_replay(jsonb)",
        "operations_purge_heartbeat(uuid,uuid,integer)",
        "operations_purge_objects_verified(uuid,uuid)",
        "operations_purge_delete_content(uuid,uuid)",
        "operations_purge_complete(uuid,uuid)",
        "operations_purge_abandon(uuid,uuid,text)",
        "operations_purge_plan(uuid,uuid)",
        "operations_purge_current(uuid,uuid)",
        "operations_purge_lock(uuid,uuid)",
        "operations_purge_view(public.workspace_purge_claims)",
        "operations_purge_mirror(public.workspace_purge_claims)",
        "operations_purge_journal(jsonb)",
        "operations_purge_replay_authorized(uuid)",
        "operations_purge_authorized(uuid)",
        "operations_purge_scope_guard()",
        "operations_purge_delete_guard()",
        "operations_purge_clock()",
    ):
        op.execute(f"DROP FUNCTION {signature}")
    op.drop_table("workspace_purge_claims")
