"""Reviewed recurring source polling with bounded durable slot admission.

Revision ID: 0015_source_polling
Revises: 0014_workspace_purge
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0015_source_polling"
down_revision: str | None = "0014_workspace_purge"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

WORKER = "conceptflowai_connection_worker"
HELPER = "conceptflowai_connection_authorizer"
PURGER = "conceptflowai_purge_authorizer"
REWRITTEN = (
    ("connection_snapshot_guard", ""),
    ("connection_identity_permanent_revoke", ""),
    ("operations_purge_plan", "uuid,uuid"),
    ("operations_purge_delete_content", "uuid,uuid"),
    ("operations_purge_complete", "uuid,uuid"),
    ("operations_workspace_plan", "uuid"),
)


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _rewrite(name: str, arguments: str, replacements: tuple[tuple[str, str], ...]) -> None:
    """Preserve the exact preceding guard for downgrade; fail on source drift."""
    changes = "\n".join(
        f"IF strpos(changed,{_literal(before)})=0 THEN RAISE EXCEPTION "
        "'Polling migration prerequisite differs'; END IF; "
        f"changed=replace(changed,{_literal(before)},{_literal(after)});"
        for before, after in replacements
    )
    op.execute(f"""
        DO $migration$ DECLARE original text; changed text; principal text; BEGIN
            original=pg_get_functiondef('public.{name}({arguments})'::regprocedure);
            SELECT pg_get_userbyid(proowner) INTO principal FROM pg_proc
                WHERE oid='public.{name}({arguments})'::regprocedure;
            EXECUTE replace(original,'FUNCTION public.{name}(',
                'FUNCTION public.{name}_before_polling(');
            EXECUTE format('ALTER FUNCTION public.{name}_before_polling({arguments}) OWNER TO %I',
                principal);
            REVOKE ALL ON FUNCTION public.{name}_before_polling({arguments}) FROM PUBLIC;
            changed=original;
            {changes}
            EXECUTE changed;
        END $migration$
    """)


def _function(signature: str, sql: str, *, owner: str = HELPER) -> None:
    op.execute(sql)
    op.execute(f"ALTER FUNCTION {signature} OWNER TO {owner}")
    op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")


def upgrade() -> None:
    op.execute(
        "ALTER TABLE source_connections ADD COLUMN poll_every_minutes integer, "
        "ADD COLUMN next_poll_at timestamptz"
    )
    op.execute("""
        ALTER TABLE source_connections ADD CONSTRAINT ck_source_connections_poll_budget CHECK (
            poll_every_minutes IS NULL OR (poll_every_minutes BETWEEN 5 AND 1440 AND
            ((1440+poll_every_minutes-1)/poll_every_minutes) *
            ((1+max_messages_per_import)*requests_per_operation)<=daily_request_limit)),
        ADD CONSTRAINT ck_source_connections_poll_state CHECK (
            (poll_every_minutes IS NULL AND next_poll_at IS NULL) OR
            (poll_every_minutes IS NOT NULL AND ((state='ACTIVE' AND next_poll_at IS NOT NULL)
                OR (state<>'ACTIVE' AND next_poll_at IS NULL))))
    """)
    op.execute(
        "CREATE INDEX ix_source_connections_poll_due ON source_connections(state,next_poll_at,id)"
    )
    op.execute(
        "ALTER TABLE source_import_jobs ADD COLUMN poll_occurrence_id uuid, "
        "ADD CONSTRAINT uq_source_import_jobs_poll UNIQUE(poll_occurrence_id)"
    )
    op.execute("""
        CREATE TABLE source_poll_occurrences (
            id uuid PRIMARY KEY, workspace_id uuid NOT NULL, owner_user_id uuid NOT NULL,
            connection_id uuid NOT NULL, connection_version integer NOT NULL,
            revocation_generation integer NOT NULL, scope_hash varchar(64) NOT NULL,
            due_from timestamptz NOT NULL, scheduled_for timestamptz NOT NULL,
            state varchar(20) NOT NULL, skipped_count integer NOT NULL,
            error_code varchar(64), job_id uuid, created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT fk_source_poll_occurrences_connection
                FOREIGN KEY(workspace_id,owner_user_id,connection_id)
                REFERENCES source_connections(workspace_id,owner_user_id,id) ON DELETE CASCADE,
            CONSTRAINT uq_source_poll_slot UNIQUE(
                connection_id,revocation_generation,scheduled_for),
            CONSTRAINT uq_source_poll_job UNIQUE(job_id),
            CONSTRAINT ck_source_poll_occurrences_scope CHECK (
                state IN ('ADMITTING','ACCEPTED','SKIPPED') AND connection_version>0
                AND revocation_generation>0 AND skipped_count>=0 AND due_from<=scheduled_for
                AND scope_hash ~ '^[0-9a-f]{64}$'),
            CONSTRAINT ck_source_poll_occurrences_outcome CHECK (
                (state IN ('ADMITTING','ACCEPTED') AND job_id IS NOT NULL AND error_code IS NULL)
                OR (state='SKIPPED' AND job_id IS NULL AND error_code IS NOT NULL))
        )
    """)
    op.execute(
        "CREATE INDEX ix_source_poll_history ON "
        "source_poll_occurrences(connection_id,scheduled_for,id)"
    )
    _permissions()
    _existing_guards()
    _poll_guards()
    _purge_coverage()
    op.execute("""
        CREATE FUNCTION conceptflowai_schema_revision() RETURNS text
        LANGUAGE sql STABLE SET search_path=pg_catalog
        AS $$ SELECT '0015_source_polling'::text $$
    """)
    op.execute("REVOKE ALL ON FUNCTION conceptflowai_schema_revision() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION conceptflowai_schema_revision() TO conceptflowai_app")


def _permissions() -> None:
    op.execute("ALTER TABLE source_poll_occurrences ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE source_poll_occurrences FORCE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON source_poll_occurrences FROM PUBLIC")
    op.execute(f"GRANT SELECT ON source_poll_occurrences TO conceptflowai_app,{WORKER},{HELPER}")
    op.execute(f"GRANT INSERT,UPDATE(state) ON source_poll_occurrences TO {WORKER}")
    op.execute(
        f"GRANT UPDATE(next_poll_at) ON source_connections TO conceptflowai_app,{WORKER},{HELPER}"
    )
    op.execute(f"GRANT INSERT ON source_import_jobs TO {WORKER}")
    op.execute("""
        CREATE POLICY source_poll_owner_read ON source_poll_occurrences FOR SELECT
        TO conceptflowai_app USING(workspace_active(workspace_id)
            AND owner_user_id=NULLIF(current_setting('app.user_id',true),'')::uuid AND EXISTS(
                SELECT 1 FROM memberships m JOIN users u ON u.id=m.user_id
                WHERE m.workspace_id=source_poll_occurrences.workspace_id
                AND m.user_id=source_poll_occurrences.owner_user_id AND u.active))
    """)
    for role, label in ((WORKER, "worker"), (HELPER, "projection")):
        op.execute(
            f"CREATE POLICY source_poll_{label}_read ON source_poll_occurrences "
            f"FOR SELECT TO {role} USING(true)"
        )
    op.execute(
        f"CREATE POLICY source_poll_worker_create ON source_poll_occurrences "
        f"FOR INSERT TO {WORKER} WITH CHECK(workspace_write_active(workspace_id))"
    )
    op.execute(
        f"CREATE POLICY source_poll_worker_finish ON source_poll_occurrences "
        f"FOR UPDATE TO {WORKER} USING(state='ADMITTING') WITH CHECK(state='ACCEPTED')"
    )
    op.execute(
        "CREATE POLICY source_import_jobs_manual_only ON source_import_jobs AS RESTRICTIVE "
        "FOR INSERT TO conceptflowai_app WITH CHECK(poll_occurrence_id IS NULL)"
    )


def _existing_guards() -> None:
    _rewrite(
        "connection_snapshot_guard",
        "",
        (
            (
                "'cursor','error_code','updated_at']",
                "'cursor','error_code','updated_at','next_poll_at']",
            ),
            (
                "NEW.state IN ('NEEDS_AUTH','REVOKED')",
                "NEW.state IN ('NEEDS_AUTH','REVOKED','PAUSED')",
            ),
            ("NEW.state<>'NEEDS_AUTH'", "NEW.state NOT IN ('NEEDS_AUTH','PAUSED')"),
        ),
    )
    _rewrite(
        "connection_identity_permanent_revoke",
        "",
        (
            (
                "SET state='REVOKED',state_version=state_version+1,",
                "SET state='REVOKED',next_poll_at=NULL,state_version=state_version+1,",
            ),
        ),
    )


def _poll_guards() -> None:
    _function(
        "connection_poll_job_insert_authorized(public.source_import_jobs)",
        """
        CREATE FUNCTION connection_poll_job_insert_authorized(candidate public.source_import_jobs)
        RETURNS boolean LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path=pg_catalog AS $$
            SELECT EXISTS(SELECT 1 FROM public.source_poll_occurrences p
                JOIN public.source_connections c ON c.id=p.connection_id
                WHERE p.id=candidate.poll_occurrence_id AND p.job_id=candidate.id
                AND p.id=NULLIF(current_setting('connection.poll_id',true),'')::uuid
                AND p.state='ADMITTING' AND public.connection_authorized(c.id)
                AND p.workspace_id=candidate.workspace_id
                AND p.owner_user_id=candidate.owner_user_id
                AND c.id=candidate.connection_id AND c.state_version=candidate.connection_version
                AND c.revocation_generation=candidate.revocation_generation
                AND c.scope_hash=candidate.scope_hash
                AND c.cursor IS NOT DISTINCT FROM candidate.cursor_before
                AND candidate.state='QUEUED' AND candidate.state_version=1 AND candidate.attempts=0
                AND candidate.capacity_held AND candidate.reservation_state='NONE'
                AND candidate.request_day IS NULL AND candidate.dispatched_at IS NULL
                AND candidate.lease_token IS NULL AND candidate.lease_expires_at IS NULL
                AND candidate.file_count=0 AND candidate.total_bytes=0
                AND candidate.page_items IS NULL
                AND NOT candidate.page_started AND candidate.started_uids='[]'::jsonb
                AND candidate.completed_uids='[]'::jsonb AND candidate.inflight_uid IS NULL
                AND candidate.cursor_after IS NULL AND candidate.retry_of_job_id IS NULL
                AND candidate.finished_at IS NULL AND candidate.error_code IS NULL
                AND candidate.request_allowance=
                    (1+c.max_messages_per_import)*c.requests_per_operation
                AND candidate.expires_at>public.connection_clock()
                AND candidate.expires_at<=c.expires_at
                AND candidate.expires_at<=candidate.created_at+interval '900 seconds')
        $$
    """,
    )
    op.execute(
        f"GRANT EXECUTE ON FUNCTION connection_poll_job_insert_authorized("
        f"public.source_import_jobs) TO {WORKER}"
    )
    op.execute(
        f"CREATE POLICY source_import_jobs_poll_create ON source_import_jobs FOR INSERT "
        f"TO {WORKER} WITH CHECK(connection_poll_job_insert_authorized(source_import_jobs))"
    )
    _function(
        "connection_poll_occurrence_guard()",
        """
        CREATE FUNCTION connection_poll_occurrence_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$
        DECLARE c public.source_connections; step interval; BEGIN
            IF TG_OP='DELETE' THEN
                IF current_user='conceptflowai_purge_authorizer' AND
                    public.operations_purge_authorized(OLD.workspace_id) THEN RETURN OLD; END IF;
                RAISE EXCEPTION 'Polling outcomes are retained' USING ERRCODE='42501';
            END IF;
            IF current_user<>'conceptflowai_connection_worker' THEN
                RAISE EXCEPTION 'Polling requires the source worker' USING ERRCODE='42501'; END IF;
            IF TG_OP='UPDATE' THEN
                IF OLD.state<>'ADMITTING' OR NEW.state<>'ACCEPTED' OR
                    (to_jsonb(NEW)-'state') IS DISTINCT FROM (to_jsonb(OLD)-'state') THEN
                    RAISE EXCEPTION 'Polling outcomes are immutable' USING ERRCODE='42501'; END IF;
                RETURN NEW;
            END IF;
            SELECT * INTO c FROM public.source_connections WHERE id=NEW.connection_id;
            step=make_interval(mins=>c.poll_every_minutes);
            IF c.id IS NULL OR c.state<>'ACTIVE' OR c.poll_every_minutes IS NULL
                OR NOT public.workspace_write_active(c.workspace_id)
                OR NEW.workspace_id<>c.workspace_id OR NEW.owner_user_id<>c.owner_user_id
                OR NEW.connection_version<>c.state_version
                OR NEW.revocation_generation<>c.revocation_generation
                OR NEW.scope_hash<>c.scope_hash OR NEW.due_from IS DISTINCT FROM c.next_poll_at
                OR NEW.scheduled_for<>NEW.due_from+NEW.skipped_count*step
                OR NEW.scheduled_for>public.connection_clock()
                OR NEW.scheduled_for+step<=public.connection_clock()
                OR NEW.state NOT IN ('ADMITTING','SKIPPED')
                OR (NEW.state='SKIPPED' AND NEW.error_code NOT IN ('SOURCE_AUTHORIZATION_REVOKED',
                    'SOURCE_POLL_OVERLAP','SOURCE_WORKSPACE_CAPACITY',
                    'SOURCE_REQUEST_QUOTA_EXCEEDED')) THEN
                RAISE EXCEPTION 'Polling slot does not match reviewed authority'
                    USING ERRCODE='42501'; END IF;
            RETURN NEW;
        END $$
    """,
    )
    op.execute(
        "CREATE TRIGGER connection_poll_occurrence_guard BEFORE INSERT OR UPDATE OR DELETE "
        "ON source_poll_occurrences FOR EACH ROW "
        "EXECUTE FUNCTION connection_poll_occurrence_guard()"
    )
    _function(
        "connection_poll_connection_guard()",
        """
        CREATE FUNCTION connection_poll_connection_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$
        DECLARE p public.source_poll_occurrences; BEGIN
            IF NEW.next_poll_at IS NOT DISTINCT FROM OLD.next_poll_at THEN RETURN NEW; END IF;
            IF NEW.state<>'ACTIVE' AND NEW.next_poll_at IS NULL THEN RETURN NEW; END IF;
            IF current_user='conceptflowai_app' AND OLD.state IN ('DRAFT','PAUSED')
                AND NEW.state='ACTIVE' AND NEW.next_poll_at=NEW.authorized_at THEN
                RETURN NEW; END IF;
            SELECT * INTO p FROM public.source_poll_occurrences WHERE
                id=NULLIF(current_setting('connection.poll_id',true),'')::uuid;
            IF current_user<>'conceptflowai_connection_worker' OR p.id IS NULL
                OR p.connection_id<>OLD.id OR p.connection_version<>OLD.state_version
                OR p.revocation_generation<>OLD.revocation_generation
                OR p.scope_hash<>OLD.scope_hash
                OR p.due_from IS DISTINCT FROM OLD.next_poll_at OR NEW.state<>'ACTIVE'
                OR NEW.next_poll_at<>p.scheduled_for+make_interval(mins=>OLD.poll_every_minutes)
                OR NEW.next_poll_at<=public.connection_clock() THEN
                RAISE EXCEPTION 'Polling cursor requires its durable slot'
                    USING ERRCODE='42501'; END IF;
            RETURN NEW;
        END $$
    """,
    )
    op.execute(
        "CREATE TRIGGER connection_poll_connection_guard BEFORE UPDATE ON source_connections "
        "FOR EACH ROW EXECUTE FUNCTION connection_poll_connection_guard()"
    )
    _function(
        "connection_poll_committed()",
        """
        CREATE FUNCTION connection_poll_committed() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE p public.source_poll_occurrences; c public.source_connections;
            j public.source_import_jobs; poll uuid; BEGIN
            IF TG_TABLE_NAME='source_poll_occurrences' THEN poll=NEW.id;
            ELSIF TG_TABLE_NAME='source_import_jobs' THEN poll=NEW.poll_occurrence_id;
            ELSE poll=NULLIF(current_setting('connection.poll_id',true),'')::uuid; END IF;
            IF poll IS NULL THEN RETURN NULL; END IF;
            SELECT * INTO p FROM public.source_poll_occurrences WHERE id=poll;
            IF p.id IS NULL THEN RAISE EXCEPTION 'Polling receipt missing'
                USING ERRCODE='23514'; END IF;
            SELECT * INTO c FROM public.source_connections WHERE id=p.connection_id;
            IF p.state='ADMITTING' OR c.id IS NULL OR NOT (
                (c.state='ACTIVE' AND c.state_version=p.connection_version
                 AND c.revocation_generation=p.revocation_generation AND
                 c.next_poll_at=p.scheduled_for+make_interval(mins=>c.poll_every_minutes)) OR
                (p.state='SKIPPED' AND p.error_code='SOURCE_AUTHORIZATION_REVOKED'
                 AND c.state='PAUSED' AND c.state_version=p.connection_version+1
                 AND c.revocation_generation=p.revocation_generation+1
                 AND c.next_poll_at IS NULL)) THEN
                RAISE EXCEPTION 'Polling outcome and next slot must commit together'
                    USING ERRCODE='23514'; END IF;
            IF p.state='ACCEPTED' THEN
                SELECT * INTO j FROM public.source_import_jobs WHERE id=p.job_id;
                IF j.id IS NULL OR j.poll_occurrence_id<>p.id OR j.connection_id<>p.connection_id
                    OR j.workspace_id<>p.workspace_id OR j.owner_user_id<>p.owner_user_id
                    OR j.connection_version<>p.connection_version
                    OR j.revocation_generation<>p.revocation_generation
                    OR j.scope_hash<>p.scope_hash THEN
                    RAISE EXCEPTION 'Polling job receipt mismatch' USING ERRCODE='23514'; END IF;
            END IF;
            RETURN NULL;
        END $$
    """,
    )
    # Check admission only. Subsequent job/cursor settlements must not revalidate
    # an old slot against the connection's newer polling watermark.
    op.execute(
        "CREATE CONSTRAINT TRIGGER connection_poll_committed AFTER INSERT OR UPDATE "
        "ON source_poll_occurrences DEFERRABLE INITIALLY DEFERRED FOR EACH ROW "
        "EXECUTE FUNCTION connection_poll_committed()"
    )
    op.execute(
        "CREATE CONSTRAINT TRIGGER connection_poll_committed AFTER INSERT "
        "ON source_import_jobs DEFERRABLE INITIALLY DEFERRED FOR EACH ROW "
        "EXECUTE FUNCTION connection_poll_committed()"
    )
    op.execute(
        "CREATE CONSTRAINT TRIGGER connection_poll_committed AFTER UPDATE "
        "ON source_connections DEFERRABLE INITIALLY DEFERRED FOR EACH ROW "
        "WHEN (OLD.next_poll_at IS DISTINCT FROM NEW.next_poll_at AND OLD.state='ACTIVE' "
        "AND NEW.state='ACTIVE') EXECUTE FUNCTION connection_poll_committed()"
    )


def _purge_coverage() -> None:
    op.execute(f"GRANT SELECT(workspace_id),DELETE ON source_poll_occurrences TO {PURGER}")
    op.execute(
        f"CREATE POLICY source_poll_purge_metadata ON source_poll_occurrences "
        f"FOR SELECT TO {PURGER} USING(true)"
    )
    op.execute(
        f"CREATE POLICY source_poll_purge_delete ON source_poll_occurrences "
        f"FOR DELETE TO {PURGER} USING(operations_purge_authorized(workspace_id))"
    )
    op.execute(
        "CREATE TRIGGER operations_purge_delete_guard BEFORE DELETE ON source_poll_occurrences "
        "FOR EACH ROW EXECUTE FUNCTION operations_purge_delete_guard()"
    )
    op.execute(
        "GRANT SELECT(workspace_id) ON source_poll_occurrences "
        "TO conceptflowai_operations_authorizer"
    )
    op.execute(
        "CREATE POLICY source_poll_operations_projection ON source_poll_occurrences "
        "FOR SELECT TO conceptflowai_operations_authorizer USING(true)"
    )
    count = (
        "'source_poll_occurrences',(SELECT count(*) FROM public.source_poll_occurrences "
        "WHERE workspace_id=scope),"
    )
    for name, arguments in (
        ("operations_purge_plan", "uuid,uuid"),
        ("operations_workspace_plan", "uuid"),
    ):
        _rewrite(
            name,
            arguments,
            (
                (
                    "'record_counts',jsonb_build_object(",
                    "'record_counts',jsonb_build_object(" + count,
                ),
            ),
        )
    remaining = (
        "EXISTS(SELECT 1 FROM public.source_poll_occurrences WHERE workspace_id=c.workspace_id) OR "
    )
    _rewrite(
        "operations_purge_delete_content",
        "uuid,uuid",
        (
            (
                "DELETE FROM public.source_import_job_files",
                "DELETE FROM public.source_poll_occurrences WHERE workspace_id=c.workspace_id;\n"
                "DELETE FROM public.source_import_job_files",
            ),
            (
                "IF EXISTS(SELECT 1 FROM public.source_import_job_files",
                "IF " + remaining + "EXISTS(SELECT 1 FROM public.source_import_job_files",
            ),
        ),
    )
    _rewrite(
        "operations_purge_complete",
        "uuid,uuid",
        (
            (
                "c.content_deleted_at IS NULL OR "
                "EXISTS(SELECT 1 FROM public.source_import_job_files",
                "c.content_deleted_at IS NULL OR "
                + remaining
                + "EXISTS(SELECT 1 FROM public.source_import_job_files",
            ),
        ),
    )


def downgrade() -> None:
    op.execute(
        "LOCK TABLE source_connections,source_import_jobs,source_poll_occurrences "
        "IN ACCESS EXCLUSIVE MODE"
    )
    op.execute("""
        DO $$ BEGIN IF EXISTS(SELECT 1 FROM source_poll_occurrences) OR EXISTS(
            SELECT 1 FROM source_connections WHERE poll_every_minutes IS NOT NULL) OR EXISTS(
            SELECT 1 FROM source_import_jobs WHERE poll_occurrence_id IS NOT NULL) THEN
            RAISE EXCEPTION 'Cannot downgrade retained polling authority' USING ERRCODE='23514';
        END IF; END $$
    """)
    op.execute("DROP FUNCTION conceptflowai_schema_revision()")
    for table, trigger in (
        ("source_connections", "connection_poll_committed"),
        ("source_connections", "connection_poll_connection_guard"),
        ("source_import_jobs", "connection_poll_committed"),
    ):
        op.execute(f"DROP TRIGGER {trigger} ON {table}")
    op.execute("DROP POLICY source_import_jobs_poll_create ON source_import_jobs")
    op.execute("DROP POLICY source_import_jobs_manual_only ON source_import_jobs")
    op.execute(f"REVOKE INSERT ON source_import_jobs FROM {WORKER}")
    for name, arguments in REWRITTEN:
        op.execute(f"""
            DO $migration$ DECLARE original text; BEGIN
                original=pg_get_functiondef('public.{name}_before_polling({arguments})'::regprocedure);
                EXECUTE replace(original,'FUNCTION public.{name}_before_polling(',
                    'FUNCTION public.{name}(');
            END $migration$
        """)
        op.execute(f"DROP FUNCTION public.{name}_before_polling({arguments})")
    op.execute("DROP TABLE source_poll_occurrences")
    for signature in (
        "connection_poll_job_insert_authorized(public.source_import_jobs)",
        "connection_poll_occurrence_guard()",
        "connection_poll_connection_guard()",
        "connection_poll_committed()",
    ):
        op.execute(f"DROP FUNCTION {signature}")
    op.execute(
        "REVOKE UPDATE(next_poll_at) ON source_connections "
        f"FROM conceptflowai_app,{WORKER},{HELPER}"
    )
    op.execute("ALTER TABLE source_import_jobs DROP COLUMN poll_occurrence_id")
    op.execute("DROP INDEX ix_source_connections_poll_due")
    op.execute(
        "ALTER TABLE source_connections DROP CONSTRAINT ck_source_connections_poll_budget, "
        "DROP CONSTRAINT ck_source_connections_poll_state, DROP COLUMN poll_every_minutes, "
        "DROP COLUMN next_poll_at"
    )
