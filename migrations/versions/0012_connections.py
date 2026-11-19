"""Scoped IMAP grants, canonical import receipts and permanent identity revocation.

Revision ID: 0012_connections
Revises: 0011_workspace_lifecycle
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0012_connections"
down_revision: str | None = "0011_workspace_lifecycle"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ACTOR = "NULLIF(current_setting('app.user_id',true),'')::uuid"
WORKER = "conceptflowai_connection_worker"
HELPER = "conceptflowai_connection_authorizer"
TABLES = (
    "source_connections",
    "source_import_jobs",
    "source_import_files",
    "source_import_job_files",
    "connection_request_windows",
    "connection_workspace_capacity",
)
IDENTITY_LOCK = "connection-identity-authority-v1"


def upgrade() -> None:
    _assert_roles()
    op.execute("""
CREATE TABLE source_connections (
	id UUID NOT NULL, 
	workspace_id UUID NOT NULL, 
	owner_user_id UUID NOT NULL, 
	name VARCHAR(100) NOT NULL, 
	provider VARCHAR(20) NOT NULL, 
	policy_id VARCHAR(64) NOT NULL, 
	policy_hash VARCHAR(64) NOT NULL, 
	source_identity VARCHAR(64) NOT NULL, 
	credential_version INTEGER NOT NULL, 
	collection_id UUID NOT NULL, 
	collection_policy_version INTEGER NOT NULL, 
	collection_policy_hash VARCHAR(64) NOT NULL, 
	authorized_role VARCHAR(20) NOT NULL, 
	daily_request_limit INTEGER NOT NULL, 
	max_messages_per_import INTEGER NOT NULL, 
	max_import_bytes INTEGER NOT NULL, 
	requests_per_operation INTEGER NOT NULL, 
	grant_max_days INTEGER NOT NULL, 
	start_mode VARCHAR(16) NOT NULL, 
	scope_hash VARCHAR(64) NOT NULL, 
	state VARCHAR(20) NOT NULL, 
	state_version INTEGER NOT NULL, 
	revocation_generation INTEGER NOT NULL, 
	expires_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	authorized_at TIMESTAMP WITH TIME ZONE, 
	replaces_connection_id UUID, 
	cursor JSONB, 
	error_code VARCHAR(64), 
	idempotency_key VARCHAR(128) NOT NULL, 
	request_hash VARCHAR(64) NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_source_connections_owner UNIQUE (workspace_id, owner_user_id, id), 
	CONSTRAINT uq_source_connections_command UNIQUE (workspace_id, owner_user_id, idempotency_key), 
	CONSTRAINT fk_source_connections_collection FOREIGN KEY(workspace_id, owner_user_id,
            collection_id) REFERENCES input_collections (workspace_id, owner_user_id, id), 
	CONSTRAINT ck_source_connections_state CHECK (provider='imap' AND state IN ('DRAFT','ACTIVE',
            'PAUSED','REVOKED','NEEDS_AUTH') AND state_version>0 AND revocation_generation>0 AND
            credential_version>0 AND collection_policy_version=1 AND authorized_role IN ('owner',
            'admin','builder')), 
	CONSTRAINT ck_source_connections_hash CHECK (policy_id ~ '^[a-z][a-z0-9_-]{0,63}$' AND
            policy_hash ~ '^[0-9a-f]{64}$' AND source_identity ~ '^[0-9a-f]{64}$' AND
            collection_policy_hash ~ '^[0-9a-f]{64}$' AND scope_hash ~ '^[0-9a-f]{64}$' AND
            request_hash ~ '^[0-9a-f]{64}$'), 
	CONSTRAINT ck_source_connections_limits CHECK (daily_request_limit BETWEEN 1 AND 10000 AND
            max_messages_per_import BETWEEN 1 AND 5 AND max_import_bytes BETWEEN 1 AND 26214400
            AND requests_per_operation BETWEEN 1 AND 40 AND grant_max_days BETWEEN 1 AND 90 AND
            start_mode IN ('new_only','existing')), 
	CONSTRAINT ck_source_connections_expiry CHECK (expires_at>created_at AND
            expires_at<=created_at+grant_max_days*interval '24 hours' AND (state<>'ACTIVE' OR
            authorized_at IS NOT NULL)), 
	CONSTRAINT ck_source_connections_cursor CHECK (cursor IS NULL OR (jsonb_typeof(cursor)='object'
            AND octet_length(cursor::text)<=2048)), 
	CONSTRAINT ck_source_connections_name CHECK (char_length(name) BETWEEN 1 AND 100), 
	FOREIGN KEY(workspace_id) REFERENCES workspaces (id) ON DELETE CASCADE, 
	FOREIGN KEY(owner_user_id) REFERENCES users (id), 
	CONSTRAINT fk_source_connections_replaces FOREIGN KEY(workspace_id,owner_user_id,
            replaces_connection_id) REFERENCES source_connections (workspace_id,owner_user_id,id)
)
    """)
    op.execute("""
CREATE TABLE source_import_jobs (
	id UUID NOT NULL, 
	workspace_id UUID NOT NULL, 
	owner_user_id UUID NOT NULL, 
	connection_id UUID NOT NULL, 
	connection_version INTEGER NOT NULL, 
	revocation_generation INTEGER NOT NULL, 
	scope_hash VARCHAR(64) NOT NULL, 
	state VARCHAR(20) NOT NULL, 
	state_version INTEGER NOT NULL, 
	retry_of_job_id UUID, 
	attempts INTEGER NOT NULL, 
	request_allowance INTEGER NOT NULL, 
	max_active_imports INTEGER NOT NULL, 
	capacity_held BOOLEAN NOT NULL, 
	request_day DATE, 
	reservation_state VARCHAR(16) NOT NULL, 
	dispatched_at TIMESTAMP WITH TIME ZONE, 
	cursor_before JSONB, 
	cursor_after JSONB, 
	page_items JSONB, 
	page_started BOOLEAN NOT NULL, 
	started_uids JSONB NOT NULL, 
	completed_uids JSONB NOT NULL, 
	inflight_uid BIGINT, 
	file_count INTEGER NOT NULL, 
	total_bytes INTEGER NOT NULL, 
	error_code VARCHAR(64), 
	lease_token UUID, 
	lease_expires_at TIMESTAMP WITH TIME ZONE, 
	lease_epoch INTEGER NOT NULL, 
	worker_id VARCHAR(100), 
	expires_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	idempotency_key VARCHAR(128) NOT NULL, 
	request_hash VARCHAR(64) NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	finished_at TIMESTAMP WITH TIME ZONE, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_source_import_jobs_owner UNIQUE (workspace_id, owner_user_id, id), 
	CONSTRAINT uq_source_import_jobs_command UNIQUE (workspace_id, owner_user_id, idempotency_key), 
	CONSTRAINT fk_source_import_jobs_connection FOREIGN KEY(workspace_id, owner_user_id,
            connection_id) REFERENCES source_connections (workspace_id, owner_user_id, id), 
	CONSTRAINT ck_source_import_jobs_state CHECK (state IN ('QUEUED','RUNNING','WAITING_SCAN',
            'FINALIZING','SUCCEEDED','FAILED','CANCELLED','NEEDS_ATTENTION') AND state_version>0
            AND attempts BETWEEN 0 AND 1 AND connection_version>0 AND revocation_generation>0), 
	CONSTRAINT ck_source_import_jobs_scope CHECK (scope_hash ~ '^[0-9a-f]{64}$' AND request_hash ~
            '^[0-9a-f]{64}$' AND request_allowance BETWEEN 1 AND 240 AND max_active_imports
            BETWEEN 1 AND 5), 
	CONSTRAINT ck_source_import_jobs_reservation CHECK (reservation_state IN ('NONE','RESERVED',
            'CHARGED','RELEASED') AND ((reservation_state='NONE' AND request_day IS NULL) OR
            (reservation_state<>'NONE' AND request_day IS NOT NULL))), 
	CONSTRAINT ck_source_import_jobs_lease CHECK ((state IN ('RUNNING','FINALIZING') AND lease_token
            IS NOT NULL AND lease_expires_at IS NOT NULL AND lease_expires_at<=expires_at) OR
            (state NOT IN ('RUNNING','FINALIZING') AND lease_token IS NULL AND lease_expires_at
            IS NULL)), 
	CONSTRAINT ck_source_import_jobs_capacity CHECK ((state IN ('QUEUED','RUNNING','WAITING_SCAN',
            'FINALIZING') AND capacity_held) OR (state IN ('SUCCEEDED','FAILED','CANCELLED',
            'NEEDS_ATTENTION') AND NOT capacity_held)), 
	CONSTRAINT ck_source_import_jobs_page CHECK (file_count BETWEEN 0 AND 100 AND total_bytes
            BETWEEN 0 AND 26214400 AND jsonb_typeof(started_uids)='array' AND
            jsonb_array_length(started_uids)<=5 AND jsonb_typeof(completed_uids)='array' AND
            jsonb_array_length(completed_uids)<=5 AND (page_items IS NULL OR
            (jsonb_typeof(page_items)='array' AND jsonb_array_length(page_items)<=5 AND
            octet_length(page_items::text)<=4096))), 
	CONSTRAINT ck_source_import_jobs_cursor CHECK ((cursor_before IS NULL OR
            (jsonb_typeof(cursor_before)='object' AND octet_length(cursor_before::text)<=2048))
            AND (cursor_after IS NULL OR (jsonb_typeof(cursor_after)='object' AND
            octet_length(cursor_after::text)<=2048))), 
	CONSTRAINT fk_source_import_jobs_retry FOREIGN KEY(workspace_id,owner_user_id,retry_of_job_id)
            REFERENCES source_import_jobs (workspace_id,owner_user_id,id)
)
    """)
    op.execute(
        "CREATE INDEX ix_source_import_jobs_claim ON source_import_jobs (state, created_at, id)"
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_source_import_jobs_active_connection ON "
        "source_import_jobs (connection_id) WHERE state IN "
        "('QUEUED','RUNNING','WAITING_SCAN','FINALIZING')"
    )
    op.execute("""
CREATE TABLE source_import_files (
	id UUID NOT NULL, 
	workspace_id UUID NOT NULL, 
	owner_user_id UUID NOT NULL, 
	collection_id UUID NOT NULL, 
	first_connection_id UUID NOT NULL, 
	first_job_id UUID NOT NULL, 
	source_identity VARCHAR(64) NOT NULL, 
	uidvalidity BIGINT NOT NULL, 
	uid BIGINT NOT NULL, 
	part VARCHAR(32) NOT NULL, 
	receipt_hash VARCHAR(64) NOT NULL, 
	artifact_ref_id UUID, 
	artifact_id UUID NOT NULL, 
	file_name VARCHAR(200) NOT NULL, 
	media_type VARCHAR(128) NOT NULL, 
	sha256 VARCHAR(64) NOT NULL, 
	size_bytes INTEGER NOT NULL, 
	object_version_id VARCHAR(1024), 
	state VARCHAR(20) NOT NULL, 
	input_item_id UUID, 
	error_code VARCHAR(64), 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_source_import_files_owner UNIQUE (workspace_id, owner_user_id, id), 
	CONSTRAINT uq_source_import_files_receipt UNIQUE (workspace_id, owner_user_id, collection_id,
            source_identity, uidvalidity, uid, part), 
	CONSTRAINT fk_source_import_files_first_job FOREIGN KEY(workspace_id, owner_user_id,
            first_job_id) REFERENCES source_import_jobs (workspace_id, owner_user_id, id), 
	CONSTRAINT fk_source_import_files_collection FOREIGN KEY(workspace_id, owner_user_id,
            collection_id) REFERENCES input_collections (workspace_id, owner_user_id, id), 
	CONSTRAINT ck_source_import_files_receipt CHECK (source_identity ~ '^[0-9a-f]{64}$' AND
            receipt_hash ~ '^[0-9a-f]{64}$' AND sha256 ~ '^[0-9a-f]{64}$' AND size_bytes BETWEEN
            1 AND 26214400), 
	CONSTRAINT ck_source_import_files_uid CHECK (uidvalidity BETWEEN 1 AND 4294967295 AND uid
            BETWEEN 1 AND 4294967295 AND char_length(part) BETWEEN 1 AND 32 AND part ~
            '^(100|[1-9][0-9]?)(\\.(100|[1-9][0-9]?)){0,7}$'), 
	CONSTRAINT ck_source_import_files_state CHECK (state IN ('STAGING','SCAN_PENDING','ENROLLED',
            'REJECTED') AND (state='STAGING' OR object_version_id IS NOT NULL) AND
            (state<>'ENROLLED' OR input_item_id IS NOT NULL) AND
            (state='ENROLLED' OR input_item_id IS NULL) AND (state<>'REJECTED' OR error_code
            IS NOT NULL)), 
	CONSTRAINT ck_source_import_files_format CHECK (char_length(file_name) BETWEEN 1 AND 200 AND
            media_type IN ('text/csv',
            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')), 
	CONSTRAINT uq_source_import_files_artifact UNIQUE (artifact_id), 
	FOREIGN KEY(first_connection_id) REFERENCES source_connections (id), 
	FOREIGN KEY(artifact_ref_id) REFERENCES artifacts (id) ON DELETE SET NULL DEFERRABLE INITIALLY
            DEFERRED, 
	FOREIGN KEY(input_item_id) REFERENCES input_items (id)
)
    """)
    op.execute("""
CREATE TABLE source_import_job_files (
	job_id UUID NOT NULL, 
	file_id UUID NOT NULL, 
	workspace_id UUID NOT NULL, 
	owner_user_id UUID NOT NULL, 
	PRIMARY KEY (job_id, file_id), 
	CONSTRAINT fk_source_import_job_files_job FOREIGN KEY(workspace_id, owner_user_id, job_id)
            REFERENCES source_import_jobs (workspace_id, owner_user_id, id), 
	CONSTRAINT fk_source_import_job_files_file FOREIGN KEY(workspace_id, owner_user_id, file_id)
            REFERENCES source_import_files (workspace_id, owner_user_id, id)
)
    """)
    op.execute("""
CREATE TABLE connection_request_windows (
	workspace_id UUID NOT NULL, 
	policy_id VARCHAR(64) NOT NULL, 
	day DATE NOT NULL, 
	daily_limit INTEGER NOT NULL, 
	reserved_requests INTEGER NOT NULL, 
	charged_unknown_requests INTEGER NOT NULL, 
	PRIMARY KEY (workspace_id, policy_id, day), 
	CONSTRAINT ck_connection_request_windows_limits CHECK (reserved_requests>=0 AND
            charged_unknown_requests>=0 AND daily_limit BETWEEN 1 AND 10000 AND
            reserved_requests+charged_unknown_requests<=daily_limit), 
	FOREIGN KEY(workspace_id) REFERENCES workspaces (id) ON DELETE CASCADE
)
    """)
    op.execute("""
CREATE TABLE connection_workspace_capacity (
	workspace_id UUID NOT NULL, 
	active_imports INTEGER NOT NULL, 
	PRIMARY KEY (workspace_id), 
	CONSTRAINT ck_connection_workspace_capacity CHECK (active_imports BETWEEN 0 AND 5), 
	FOREIGN KEY(workspace_id) REFERENCES workspaces (id) ON DELETE CASCADE
)
    """)
    _projections()
    _source_policies()
    _import_policies()
    _snapshot_guards()
    _revocation_guards()


def _assert_roles() -> None:
    op.execute("""
        DO $$ BEGIN
            IF (SELECT count(*) FROM pg_roles WHERE rolname IN
                ('conceptflowai_connection_worker','conceptflowai_connection_authorizer'))<>2
                OR EXISTS(SELECT 1 FROM pg_roles r WHERE r.rolname IN
                    ('conceptflowai_connection_worker','conceptflowai_connection_authorizer')
                    AND (r.rolsuper OR r.rolbypassrls OR r.rolcreatedb OR r.rolcreaterole
                        OR r.rolreplication OR r.rolinherit
                        OR r.rolcanlogin<>(r.rolname='conceptflowai_connection_worker')))
                OR EXISTS(SELECT 1 FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.member
                    WHERE r.rolname IN
                        ('conceptflowai_connection_worker',
            'conceptflowai_connection_authorizer')) THEN
                RAISE EXCEPTION 'Provision the restricted connection principals before migration';
            END IF;
        END $$
    """)
    op.execute(f"GRANT USAGE ON SCHEMA public TO {WORKER},{HELPER}")
    for role in (WORKER, HELPER):
        op.execute(
            f"GRANT EXECUTE ON FUNCTION workspace_active(uuid),"
            f"workspace_write_active(uuid) TO {role}"
        )
        op.execute(f"GRANT SELECT(id,lifecycle_state,lifecycle_version) ON workspaces TO {role}")
        op.execute(
            f"CREATE POLICY workspaces_connection_{role} ON workspaces "
            f"FOR SELECT TO {role} USING(true)"
        )
    _clock()


def _install(
    signature: str, sql: str, *, helper: bool = False, callers: tuple[str, ...] = ()
) -> None:
    op.execute(sql)
    if helper:
        op.execute(f"ALTER FUNCTION {signature} OWNER TO {HELPER}")
    op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
    for role in callers:
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO {role}")


def _owned(table: str, *, edit: bool = False) -> str:
    role = " AND m.role IN ('owner','admin','builder')" if edit else ""
    return (
        f"owner_user_id={ACTOR} AND workspace_active(workspace_id) "
        "AND EXISTS(SELECT 1 FROM memberships m JOIN users u ON u.id=m.user_id "
        f"WHERE m.workspace_id={table}.workspace_id AND m.user_id={ACTOR} AND u.active{role})"
    )


def _projections() -> None:
    columns = {
        "users": "id,active",
        "memberships": "workspace_id,user_id,role",
        "input_collections": "id,workspace_id,owner_user_id,state,policy_version,policy_hash,"
        "source_format,required_columns,sheet_name,header_row,max_size_bytes",
        "artifacts": "id,workspace_id,owner_user_id,origin,profile,state,object_key,created_at,"
        "error_code,file_name,media_type,expected_size_bytes,expected_sha256,object_version_id,"
        "verified_sha256,verified_size_bytes,preview,expires_at,upload_expires_at",
        "input_items": "id,workspace_id,owner_user_id,collection_id,artifact_id,artifact_ref_id,"
        "artifact_version_id,artifact_sha256,artifact_size_bytes,media_type,state",
    }
    for table, projection in columns.items():
        op.execute(f"GRANT SELECT({projection}) ON {table} TO {HELPER}")
        if table != "users":
            op.execute(
                f"CREATE POLICY {table}_connection_projection ON {table} "
                f"FOR SELECT TO {HELPER} USING(true)"
            )
    for table in TABLES:
        op.execute(f"REVOKE ALL ON {table} FROM PUBLIC")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"GRANT SELECT ON {table} TO {HELPER},{WORKER}")
        op.execute(
            f"CREATE POLICY {table}_projection ON {table} FOR SELECT TO {HELPER} USING(true)"
        )
        op.execute(
            f"CREATE POLICY {table}_worker_read ON {table} FOR SELECT TO {WORKER} USING(true)"
        )
    _projection_functions()


def _source_policies() -> None:
    for table in TABLES[:4]:
        op.execute(f"GRANT SELECT ON {table} TO conceptflowai_app")
        op.execute(
            f"CREATE POLICY {table}_owner_read ON {table} FOR SELECT "
            f"TO conceptflowai_app USING({_owned(table)})"
        )
    for table in TABLES[4:]:
        member = (
            "workspace_active(workspace_id) AND EXISTS(SELECT 1 FROM memberships m "
            f"JOIN users u ON u.id=m.user_id WHERE m.workspace_id={table}.workspace_id "
            f"AND m.user_id={ACTOR} AND u.active AND m.role IN ('owner','admin','builder'))"
        )
        if table == "connection_request_windows":
            member += (
                f" AND EXISTS(SELECT 1 FROM source_connections c "
                f"WHERE c.workspace_id={table}.workspace_id AND c.policy_id={table}.policy_id "
                f"AND c.owner_user_id={ACTOR})"
            )
        op.execute(f"GRANT SELECT,INSERT,UPDATE ON {table} TO conceptflowai_app,{WORKER}")
        op.execute(
            f"CREATE POLICY {table}_owner ON {table} FOR ALL TO conceptflowai_app "
            f"USING({member}) WITH CHECK({member})"
        )
        op.execute(
            f"CREATE POLICY {table}_worker ON {table} FOR ALL TO {WORKER} "
            "USING(true) WITH CHECK(true)"
        )
    op.execute("GRANT INSERT ON source_connections,source_import_jobs TO conceptflowai_app")
    create_connection = (
        _owned("source_connections", edit=True) + " "
        "AND state='DRAFT' AND state_version=1 AND revocation_generation=1 AND cursor IS NULL "
        "AND authorized_at IS NULL AND EXISTS(SELECT 1 FROM memberships m WHERE "
        "m.workspace_id=source_connections.workspace_id AND "
        "m.user_id=source_connections.owner_user_id "
        "AND m.role=source_connections.authorized_role) AND EXISTS(SELECT 1 FROM "
        "input_collections p "
        "WHERE p.id=source_connections.collection_id AND "
        "p.workspace_id=source_connections.workspace_id "
        "AND p.owner_user_id=source_connections.owner_user_id AND p.state='ACTIVE' "
        "AND p.policy_version=source_connections.collection_policy_version "
        "AND p.policy_hash=source_connections.collection_policy_hash) "
        "AND (replaces_connection_id IS NULL OR connection_replacement_authorized("
        "workspace_id,owner_user_id,replaces_connection_id))"
    )
    op.execute(
        "CREATE POLICY source_connections_owner_create ON source_connections FOR INSERT "
        f"TO conceptflowai_app WITH CHECK({create_connection})"
    )
    create_job = (
        _owned("source_import_jobs", edit=True) + " "
        "AND state='QUEUED' AND state_version=1 AND attempts=0 AND capacity_held "
        "AND reservation_state='NONE' AND dispatched_at IS NULL AND lease_token IS NULL "
        "AND file_count=0 AND total_bytes=0 AND page_items IS NULL AND NOT page_started "
        "AND started_uids='[]'::jsonb AND completed_uids='[]'::jsonb AND inflight_uid IS NULL "
        "AND cursor_after IS NULL AND EXISTS(SELECT 1 FROM source_connections c "
        "WHERE c.id=source_import_jobs.connection_id AND connection_authorized(c.id) "
        "AND c.workspace_id=source_import_jobs.workspace_id "
        "AND c.owner_user_id=source_import_jobs.owner_user_id "
        "AND c.state_version=source_import_jobs.connection_version "
        "AND c.revocation_generation=source_import_jobs.revocation_generation "
        "AND c.scope_hash=source_import_jobs.scope_hash "
        "AND c.cursor IS NOT DISTINCT FROM source_import_jobs.cursor_before "
        "AND "
        "source_import_jobs.request_allowance=(1+c.max_messages_per_import)"
        "*c.requests_per_operation) "
        "AND (retry_of_job_id IS NULL OR connection_retry_authorized("
        "workspace_id,owner_user_id,connection_id,retry_of_job_id))"
    )
    op.execute(
        "CREATE POLICY source_import_jobs_owner_create ON source_import_jobs FOR INSERT "
        f"TO conceptflowai_app WITH CHECK({create_job})"
    )
    op.execute(
        "GRANT UPDATE(state,state_version,revocation_generation,authorized_at,error_code,"
        "updated_at) ON source_connections TO conceptflowai_app"
    )
    op.execute(
        "CREATE POLICY source_connections_owner_change ON source_connections FOR UPDATE "
        f"TO conceptflowai_app USING({_owned('source_connections', edit=True)}) "
        f"WITH CHECK({_owned('source_connections', edit=True)})"
    )
    op.execute(
        "GRANT UPDATE(state,state_version,reservation_state,capacity_held,error_code,"
        "lease_token,lease_expires_at,updated_at,finished_at) ON source_import_jobs"
        " TO conceptflowai_app"
    )
    op.execute(
        "CREATE POLICY source_import_jobs_owner_cancel ON source_import_jobs FOR UPDATE "
        f"TO conceptflowai_app USING({_owned('source_import_jobs', edit=True)}) "
        f"WITH CHECK({_owned('source_import_jobs', edit=True)} AND state='CANCELLED')"
    )
    op.execute(
        "GRANT UPDATE(state,state_version,revocation_generation,cursor,error_code,updated_at) "
        f"ON source_connections TO {WORKER}"
    )
    op.execute(
        "CREATE POLICY source_connections_worker_change ON source_connections FOR UPDATE "
        f"TO {WORKER} USING(true) WITH CHECK(true)"
    )
    op.execute(
        "GRANT UPDATE(state,state_version,attempts,capacity_held,request_day,reservation_state,"
        "dispatched_at,cursor_after,page_items,page_started,started_uids,completed_uids,inflight_uid,"
        "file_count,total_bytes,error_code,lease_token,lease_expires_at,lease_epoch,worker_id,updated_at,"
        f"finished_at) ON source_import_jobs TO {WORKER}"
    )
    op.execute(
        "CREATE POLICY source_import_jobs_worker_change ON source_import_jobs FOR UPDATE "
        f"TO {WORKER} USING(true) WITH CHECK(true)"
    )
    op.execute(f"GRANT INSERT ON source_import_files,source_import_job_files TO {WORKER}")
    op.execute(
        f"GRANT UPDATE(object_version_id,state,input_item_id,error_code) "
        f"ON source_import_files TO {WORKER}"
    )
    _file_insert_function()
    op.execute(
        "CREATE POLICY source_import_files_worker_stage ON source_import_files FOR INSERT "
        f"TO {WORKER} WITH CHECK(state='STAGING' AND input_item_id IS NULL "
        "AND object_version_id IS NULL AND artifact_ref_id=artifact_id "
        "AND connection_file_insert_authorized(source_import_files))"
    )
    op.execute(
        "CREATE POLICY source_import_job_files_worker_link ON source_import_job_files "
        f"FOR INSERT TO {WORKER} WITH CHECK(EXISTS(SELECT 1 FROM source_import_jobs j "
        "JOIN source_connections c ON c.id=j.connection_id "
        "JOIN source_import_files f ON f.id=source_import_job_files.file_id "
        "WHERE j.id=source_import_job_files.job_id AND connection_current_job_authorized(j.id) "
        "AND j.state='RUNNING' AND j.inflight_uid=f.uid "
        "AND j.workspace_id=source_import_job_files.workspace_id "
        "AND j.owner_user_id=source_import_job_files.owner_user_id AND "
        "f.workspace_id=j.workspace_id "
        "AND f.owner_user_id=j.owner_user_id AND f.collection_id=c.collection_id "
        "AND f.source_identity=c.source_identity "
        "AND (j.cursor_after->>'uidvalidity')::bigint=f.uidvalidity "
        "AND j.page_items @> jsonb_build_array(jsonb_build_object('uid',f.uid))))"
    )
    scope = (
        "EXISTS(SELECT 1 FROM source_import_job_files l "
        "JOIN source_import_jobs j ON j.id=l.job_id JOIN source_connections c ON "
        "c.id=j.connection_id "
        "WHERE l.file_id=source_import_files.id AND connection_current_job_authorized(j.id) "
        "AND c.collection_id=source_import_files.collection_id "
        "AND c.source_identity=source_import_files.source_identity)"
    )
    op.execute(
        "CREATE POLICY source_import_files_worker_finish ON source_import_files "
        f"FOR UPDATE TO {WORKER} USING({scope}) WITH CHECK({scope})"
    )
    op.execute(
        "GRANT UPDATE(state,state_version,revocation_generation,error_code,updated_at) "
        f"ON source_connections TO {HELPER}"
    )
    op.execute(
        "CREATE POLICY source_connections_permanent_revoke ON source_connections "
        f"FOR UPDATE TO {HELPER} USING(true) WITH CHECK(state='REVOKED')"
    )


def _import_policies() -> None:
    op.execute(f"GRANT INSERT ON artifacts,input_items TO {WORKER}")
    op.execute(f"GRANT UPDATE(state,object_version_id) ON artifacts TO {WORKER}")
    op.execute(f"GRANT SELECT(id,state,object_version_id,created_at) ON artifacts TO {WORKER}")
    artifact = (
        "EXISTS(SELECT 1 FROM source_import_files f "
        "JOIN source_import_job_files l ON l.file_id=f.id JOIN source_import_jobs j"
        " ON j.id=l.job_id "
        "JOIN source_connections c ON c.id=j.connection_id WHERE f.artifact_id=artifacts.id "
        "AND f.artifact_ref_id=artifacts.id AND f.state='STAGING' "
        "AND connection_current_job_authorized(j.id) AND j.state='RUNNING' "
        "AND f.workspace_id=artifacts.workspace_id AND f.owner_user_id=artifacts.owner_user_id "
        "AND f.collection_id=c.collection_id AND f.source_identity=c.source_identity "
        "AND f.file_name=artifacts.file_name AND f.media_type=artifacts.media_type "
        "AND f.sha256=artifacts.expected_sha256 AND f.size_bytes=artifacts.expected_size_bytes)"
    )
    op.execute(
        "CREATE POLICY artifacts_connection_stage ON artifacts FOR INSERT "
        f"TO {WORKER} WITH CHECK(workspace_write_active(workspace_id) AND origin='UPLOAD' "
        "AND state='UPLOADING' AND object_version_id IS NULL AND verified_sha256 IS NULL "
        "AND verified_size_bytes IS NULL AND preview IS NULL AND " + artifact + ")"
    )
    binding = artifact.replace("f.state='STAGING'", "f.state IN ('STAGING','SCAN_PENDING')")
    op.execute(
        f"CREATE POLICY artifacts_connection_read ON artifacts FOR SELECT TO {WORKER} "
        f"USING({binding})"
    )
    op.execute(
        f"CREATE POLICY artifacts_connection_bind ON artifacts FOR UPDATE TO {WORKER} "
        f"USING(workspace_active(workspace_id) AND {binding}) "
        "WITH CHECK(workspace_write_active(workspace_id) AND origin='UPLOAD' AND "
        "state='SCAN_PENDING' "
        "AND verified_sha256 IS NULL AND verified_size_bytes IS NULL AND preview IS NULL "
        "AND object_version_id IS NOT NULL)"
    )
    _item_insert_function()
    op.execute(
        f"CREATE POLICY input_items_connection_enroll ON input_items FOR INSERT TO {WORKER} "
        "WITH CHECK(workspace_write_active(workspace_id) AND state='AVAILABLE' AND state_version=1 "
        "AND reserved_run_id IS NULL AND consumed_at IS NULL AND error_code IS NULL "
        "AND connection_item_insert_authorized(input_items))"
    )


def _snapshot_guards() -> None:
    _guard_functions()
    for table, function in (
        ("source_connections", "connection_snapshot_guard"),
        ("source_import_jobs", "connection_job_snapshot_guard"),
        ("source_import_files", "connection_file_snapshot_guard"),
        ("connection_request_windows", "connection_quota_guard"),
        ("connection_workspace_capacity", "connection_quota_guard"),
    ):
        op.execute(
            f"CREATE TRIGGER {function} BEFORE UPDATE ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION {function}()"
        )
    op.execute(
        "CREATE TRIGGER connection_artifact_bind_guard BEFORE UPDATE ON artifacts "
        "FOR EACH ROW EXECUTE FUNCTION connection_artifact_bind_guard()"
    )
    for table, function in (
        ("source_import_files", "connection_receipt_committed"),
        ("artifacts", "connection_receipt_committed"),
        ("source_connections", "connection_cursor_committed"),
        ("source_import_jobs", "connection_cursor_committed"),
        ("source_import_jobs", "connection_request_accounting_committed"),
        ("connection_request_windows", "connection_request_accounting_committed"),
        ("source_import_jobs", "connection_capacity_committed"),
        ("connection_workspace_capacity", "connection_capacity_committed"),
        ("source_import_jobs", "connection_file_counters_committed"),
        ("source_import_job_files", "connection_file_counters_committed"),
    ):
        op.execute(
            f"CREATE CONSTRAINT TRIGGER {function} AFTER INSERT OR UPDATE ON {table} "
            f"DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION {function}()"
        )


def _revocation_guards() -> None:
    _revocation_functions()
    for table, column in (("users", "active"), ("memberships", "role")):
        op.execute(
            f"CREATE TRIGGER connection_identity_statement_lock BEFORE UPDATE OF {column} "
            f"OR DELETE ON {table} FOR EACH STATEMENT "
            "EXECUTE FUNCTION connection_identity_statement_lock()"
        )
        op.execute(
            f"CREATE TRIGGER connection_identity_permanent_revoke AFTER UPDATE OF {column} "
            f"OR DELETE ON {table} FOR EACH ROW "
            "EXECUTE FUNCTION connection_identity_permanent_revoke()"
        )
    _lifecycle_policies()
    _operations_projection()


def _lifecycle_policies() -> None:
    for table in TABLES:
        op.execute(
            f"CREATE POLICY {table}_active_read ON {table} AS RESTRICTIVE FOR SELECT "
            "TO conceptflowai_app USING(workspace_active(workspace_id))"
        )
        for command in ("INSERT", "UPDATE", "DELETE"):
            check = "WITH CHECK" if command == "INSERT" else "USING"
            suffix = (
                " WITH CHECK(workspace_write_active(workspace_id))" if command == "UPDATE" else ""
            )
            op.execute(
                f"CREATE POLICY {table}_active_{command.lower()} ON {table} AS RESTRICTIVE "
                f"FOR {command} TO conceptflowai_app {check}"
                f"(workspace_write_active(workspace_id)){suffix}"
            )
    for table in ("source_import_files", "source_import_job_files"):
        op.execute(
            f"CREATE POLICY {table}_active_stage ON {table} AS RESTRICTIVE FOR INSERT "
            f"TO {WORKER} WITH CHECK(workspace_write_active(workspace_id))"
        )
        op.execute(
            f"CREATE POLICY {table}_active_finish ON {table} AS RESTRICTIVE FOR UPDATE "
            f"TO {WORKER} USING(workspace_write_active(workspace_id)) "
            "WITH CHECK(workspace_write_active(workspace_id))"
        )
    for table in TABLES[4:]:
        op.execute(
            f"CREATE POLICY {table}_active_create ON {table} AS RESTRICTIVE FOR INSERT "
            f"TO {WORKER} WITH CHECK(workspace_write_active(workspace_id))"
        )


def _operations_projection() -> None:
    for table in TABLES:
        extra = ",state,lease_expires_at" if table == "source_import_jobs" else ""
        op.execute(
            f"GRANT SELECT(workspace_id{extra}) ON {table} TO conceptflowai_operations_authorizer"
        )
        op.execute(
            f"CREATE POLICY {table}_operations_projection ON {table} FOR SELECT "
            "TO conceptflowai_operations_authorizer USING(true)"
        )
    _replace_operations_plan(include_connections=True)


def _clock() -> None:
    _install(
        "connection_clock()",
        """
CREATE FUNCTION connection_clock() RETURNS timestamptz
        LANGUAGE sql VOLATILE SET search_path=pg_catalog AS $$ SELECT clock_timestamp() $$
        """,
        helper=False,
        callers=(WORKER, HELPER, "conceptflowai_app"),
    )


def _projection_functions() -> None:
    _install(
        "connection_replacement_authorized(uuid,uuid,uuid)",
        """
        CREATE FUNCTION connection_replacement_authorized(scope uuid,actor uuid,replaced uuid)
        RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
            SELECT actor=NULLIF(current_setting('app.user_id',true),'')::uuid AND EXISTS(
                SELECT 1 FROM public.source_connections c WHERE c.id=replaced
                    AND c.workspace_id=scope AND c.owner_user_id=actor
                    AND c.state IN ('REVOKED','NEEDS_AUTH','PAUSED'))
        $$
    """,
        helper=True,
        callers=("conceptflowai_app",),
    )
    _install(
        "connection_retry_authorized(uuid,uuid,uuid,uuid)",
        """
        CREATE FUNCTION connection_retry_authorized(scope uuid,actor uuid,
            connection uuid,previous uuid)
        RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
            SELECT actor=NULLIF(current_setting('app.user_id',true),'')::uuid AND EXISTS(
                SELECT 1 FROM public.source_import_jobs j WHERE j.id=previous
                    AND j.workspace_id=scope AND j.owner_user_id=actor
                    AND j.connection_id=connection
                    AND j.state IN ('FAILED','CANCELLED','NEEDS_ATTENTION'))
        $$
    """,
        helper=True,
        callers=("conceptflowai_app",),
    )
    _install(
        "connection_authorized(uuid)",
        """
CREATE FUNCTION connection_authorized(connection uuid) RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
            SELECT EXISTS(SELECT 1 FROM public.source_connections c
                JOIN public.users u ON u.id=c.owner_user_id
                JOIN public.memberships m ON m.user_id=c.owner_user_id AND
            m.workspace_id=c.workspace_id
                JOIN public.workspaces w ON w.id=c.workspace_id
                JOIN public.input_collections p ON p.id=c.collection_id
                WHERE c.id=connection AND c.state='ACTIVE' AND
            c.expires_at>public.connection_clock()
                AND u.active AND w.lifecycle_state='ACTIVE' AND m.role=c.authorized_role
                AND m.role IN ('owner','admin','builder') AND p.state='ACTIVE'
                AND p.workspace_id=c.workspace_id AND p.owner_user_id=c.owner_user_id
                AND p.policy_version=c.collection_policy_version AND
            p.policy_hash=c.collection_policy_hash
                AND (session_user='conceptflowai_connection_worker' OR
                    c.owner_user_id=NULLIF(current_setting('app.user_id',true),'')::uuid))
        $$
        """,
        helper=True,
        callers=(WORKER, "conceptflowai_app"),
    )
    _install(
        "connection_lock_authority(uuid)",
        """
CREATE FUNCTION connection_lock_authority(connection uuid) RETURNS boolean
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path=pg_catalog AS $$ BEGIN
            PERFORM
            pg_advisory_xact_lock_shared(hashtextextended('connection-identity-authority-v1',0));
            RETURN public.connection_authorized(connection);
        END $$
        """,
        helper=True,
        callers=(WORKER, "conceptflowai_app"),
    )
    _install(
        "connection_job_authorized(uuid,uuid)",
        """
CREATE FUNCTION connection_job_authorized(job uuid,token uuid) RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
            SELECT EXISTS(SELECT 1 FROM public.source_import_jobs j JOIN public.source_connections c
                ON c.id=j.connection_id WHERE j.id=job AND j.state IN ('RUNNING','FINALIZING')
                AND j.lease_token=token AND j.lease_expires_at>public.connection_clock()
                AND j.expires_at>public.connection_clock() AND j.capacity_held
                AND j.workspace_id=c.workspace_id AND j.owner_user_id=c.owner_user_id
                AND j.connection_version=c.state_version AND
            j.revocation_generation=c.revocation_generation
                AND j.scope_hash=c.scope_hash AND public.connection_authorized(c.id))
        $$
        """,
        helper=True,
        callers=(WORKER,),
    )
    _install(
        "connection_current_job_authorized(uuid)",
        """
CREATE FUNCTION connection_current_job_authorized(job uuid) RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
            SELECT job=NULLIF(current_setting('connection.job_id',true),'')::uuid
                AND public.connection_job_authorized(job,
                    NULLIF(current_setting('connection.lease_token',true),'')::uuid)
        $$
        """,
        helper=True,
        callers=(WORKER, "conceptflowai_app"),
    )
    _install(
        "connection_import_collection(uuid,uuid)",
        """
CREATE FUNCTION connection_import_collection(job uuid,token uuid) RETURNS jsonb
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
            SELECT jsonb_build_object('id',p.id,'workspace_id',p.workspace_id,
                'owner_user_id',p.owner_user_id,'state',p.state,'policy_version',p.policy_version,
                'policy_hash',p.policy_hash,'source_format',p.source_format,
                'required_columns',p.required_columns,'sheet_name',p.sheet_name,
                'header_row',p.header_row,'max_size_bytes',p.max_size_bytes)
            FROM public.source_import_jobs j JOIN public.source_connections c ON
            c.id=j.connection_id
                JOIN public.input_collections p ON p.id=c.collection_id
            WHERE j.id=job AND public.connection_job_authorized(job,token)
        $$
        """,
        helper=True,
        callers=(WORKER,),
    )
    _install(
        "connection_import_artifact(uuid,uuid,uuid)",
        """
CREATE FUNCTION connection_import_artifact(job uuid,token uuid,file uuid) RETURNS jsonb
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
            SELECT jsonb_build_object('id',a.id,'workspace_id',a.workspace_id,'owner_user_id',
            a.owner_user_id,
                'origin',a.origin,'profile',a.profile,'state',a.state,'file_name',a.file_name,
                'object_key',a.object_key,'created_at',a.created_at,'error_code',a.error_code,
                'media_type',a.media_type,'expected_size_bytes',a.expected_size_bytes,
                'expected_sha256',a.expected_sha256,'object_version_id',a.object_version_id,
                'verified_sha256',a.verified_sha256,'verified_size_bytes',a.verified_size_bytes,
                'preview',a.preview,'expires_at',a.expires_at,'upload_expires_at',
            a.upload_expires_at)
            FROM public.source_import_job_files l JOIN public.source_import_files f ON
            f.id=l.file_id
                JOIN public.source_import_jobs j ON j.id=l.job_id
                JOIN public.source_connections c ON c.id=j.connection_id
                JOIN public.artifacts a ON a.id=f.artifact_ref_id
            WHERE l.job_id=job AND f.id=file AND public.connection_job_authorized(job,token)
                AND f.collection_id=c.collection_id AND f.source_identity=c.source_identity
                AND a.id=f.artifact_id AND a.workspace_id=f.workspace_id AND
            a.owner_user_id=f.owner_user_id
                AND a.origin='UPLOAD' AND a.media_type=f.media_type AND a.file_name=f.file_name
                AND a.expected_sha256=f.sha256 AND a.expected_size_bytes=f.size_bytes
                AND (f.object_version_id IS NULL OR f.object_version_id=a.object_version_id)
        $$
        """,
        helper=True,
        callers=(WORKER,),
    )
    _install(
        "connection_activation_authorized(public.source_connections)",
        """
CREATE FUNCTION connection_activation_authorized(candidate public.source_connections) RETURNS
            boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
SELECT EXISTS(SELECT 1 FROM public.users u JOIN public.memberships m ON m.user_id=u.id
JOIN public.workspaces w ON w.id=m.workspace_id
JOIN public.input_collections p ON p.id=candidate.collection_id
WHERE u.id=candidate.owner_user_id AND u.active AND m.workspace_id=candidate.workspace_id
AND m.role=candidate.authorized_role AND m.role IN ('owner','admin','builder')
AND w.lifecycle_state='ACTIVE' AND p.workspace_id=candidate.workspace_id
AND p.owner_user_id=candidate.owner_user_id AND p.state='ACTIVE'
AND p.policy_version=candidate.collection_policy_version
AND p.policy_hash=candidate.collection_policy_hash
AND candidate.owner_user_id=NULLIF(current_setting('app.user_id',true),'')::uuid)
$$
        """,
        helper=True,
        callers=("conceptflowai_app",),
    )
    _install(
        "connection_job_scan_ready(uuid)",
        """
CREATE FUNCTION connection_job_scan_ready(job uuid) RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
            SELECT EXISTS(SELECT 1 FROM public.source_import_jobs j JOIN public.source_connections c
                ON c.id=j.connection_id WHERE j.id=job AND j.state='WAITING_SCAN'
                AND j.expires_at>public.connection_clock() AND public.connection_authorized(c.id)
                AND j.connection_version=c.state_version AND
            j.revocation_generation=c.revocation_generation
                AND j.scope_hash=c.scope_hash AND NOT EXISTS(
                    SELECT 1 FROM public.source_import_job_files l JOIN public.source_import_files
            f ON f.id=l.file_id
                    LEFT JOIN public.artifacts a ON a.id=f.artifact_ref_id WHERE l.job_id=j.id
                    AND f.state NOT IN ('ENROLLED','REJECTED')
                    AND a.state IN ('UPLOADING','SCAN_PENDING','SCANNING','STAGING')))
        $$
        """,
        helper=True,
        callers=(WORKER,),
    )
    _install(
        "connection_import_item_count(uuid,uuid)",
        """
CREATE FUNCTION connection_import_item_count(job uuid,token uuid) RETURNS bigint
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
            SELECT count(*) FROM public.input_items i JOIN public.source_connections c ON
            c.collection_id=i.collection_id
                JOIN public.source_import_jobs j ON j.connection_id=c.id
                WHERE j.id=job AND j.state='FINALIZING' AND
            public.connection_job_authorized(job,token)
                    AND i.owner_user_id=j.owner_user_id AND i.workspace_id=j.workspace_id AND
            i.state<>'CONSUMED'
        $$
        """,
        helper=True,
        callers=(WORKER,),
    )


def _file_insert_function() -> None:
    _install(
        "connection_file_insert_authorized(public.source_import_files)",
        """
CREATE FUNCTION connection_file_insert_authorized(candidate public.source_import_files) RETURNS
            boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
SELECT EXISTS(SELECT 1 FROM public.source_import_jobs j
JOIN public.source_connections c ON c.id=j.connection_id
WHERE j.id=candidate.first_job_id AND j.connection_id=candidate.first_connection_id
AND public.connection_current_job_authorized(j.id) AND j.state='RUNNING'
AND j.page_started AND j.dispatched_at IS NOT NULL AND j.reservation_state='CHARGED'
AND j.inflight_uid=candidate.uid AND (j.cursor_after->>'uidvalidity')::bigint=candidate.uidvalidity
AND j.page_items @> jsonb_build_array(jsonb_build_object('uid',candidate.uid))
AND c.workspace_id=candidate.workspace_id AND c.owner_user_id=candidate.owner_user_id
AND c.collection_id=candidate.collection_id AND c.source_identity=candidate.source_identity
AND candidate.size_bytes<=c.max_import_bytes)
$$
        """,
        helper=True,
        callers=(WORKER,),
    )


def _item_insert_function() -> None:
    _install(
        "connection_item_insert_authorized(public.input_items)",
        """
CREATE FUNCTION connection_item_insert_authorized(candidate public.input_items) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
SELECT EXISTS(SELECT 1 FROM public.source_import_files f
JOIN public.source_import_job_files l ON l.file_id=f.id
JOIN public.source_import_jobs j ON j.id=l.job_id
JOIN public.source_connections c ON c.id=j.connection_id
JOIN public.artifacts a ON a.id=f.artifact_ref_id
WHERE f.artifact_id=candidate.artifact_id AND f.artifact_id=candidate.artifact_ref_id
AND f.state='SCAN_PENDING' AND public.connection_current_job_authorized(j.id)
AND j.state='FINALIZING' AND f.workspace_id=candidate.workspace_id
AND f.owner_user_id=candidate.owner_user_id AND f.collection_id=candidate.collection_id
AND c.collection_id=f.collection_id AND c.source_identity=f.source_identity
AND a.origin='UPLOAD' AND a.state='READY' AND a.expires_at>public.connection_clock()
AND a.object_version_id=f.object_version_id AND a.verified_sha256=f.sha256
AND a.verified_size_bytes=f.size_bytes AND candidate.artifact_version_id=f.object_version_id
AND candidate.artifact_sha256=f.sha256 AND candidate.artifact_size_bytes=f.size_bytes
AND candidate.media_type=f.media_type)
$$
        """,
        helper=True,
        callers=(WORKER,),
    )


def _guard_functions() -> None:
    _install(
        "connection_snapshot_guard()",
        """
CREATE FUNCTION connection_snapshot_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$
        DECLARE job public.source_import_jobs; BEGIN
            IF (to_jsonb(NEW)-ARRAY['state','state_version','revocation_generation','authorized_at',
                'cursor','error_code','updated_at']) IS DISTINCT FROM
                (to_jsonb(OLD)-ARRAY['state','state_version','revocation_generation',
            'authorized_at',
                'cursor','error_code','updated_at']) THEN
                RAISE EXCEPTION 'Connection scope is immutable' USING ERRCODE='42501'; END IF;
            IF OLD.state='REVOKED' AND NEW IS DISTINCT FROM OLD THEN
                RAISE EXCEPTION 'Revoked connections cannot revive' USING ERRCODE='42501'; END IF;
            IF NEW.state_version<OLD.state_version OR NEW.state_version>OLD.state_version+1
                OR (NEW.state<>OLD.state AND NEW.state_version<>OLD.state_version+1)
                OR NEW.revocation_generation<OLD.revocation_generation
                OR NEW.revocation_generation>OLD.revocation_generation+1 THEN
                RAISE EXCEPTION 'Invalid connection generation' USING ERRCODE='23514'; END IF;
            IF current_user='conceptflowai_connection_authorizer' THEN
                IF NEW.state<>'REVOKED' OR NEW.revocation_generation<>OLD.revocation_generation+1
                    OR NEW.state_version<>OLD.state_version+1
                    OR NEW.authorized_at IS DISTINCT FROM OLD.authorized_at
                    OR NEW.cursor IS DISTINCT FROM OLD.cursor THEN
                    RAISE EXCEPTION 'Identity revocation cannot edit source authority' USING
            ERRCODE='42501'; END IF;
                RETURN NEW;
            END IF;
            PERFORM
            pg_advisory_xact_lock_shared(hashtextextended('connection-identity-authority-v1',0));
            IF NOT public.workspace_write_active(NEW.workspace_id) THEN
                IF current_user='conceptflowai_connection_worker' AND NEW.cursor IS NOT DISTINCT
            FROM OLD.cursor
                    AND NEW.state IN ('NEEDS_AUTH','REVOKED') THEN RETURN NEW; END IF;
                RAISE EXCEPTION 'Workspace is fenced' USING ERRCODE='42501'; END IF;
            IF NEW.state<>OLD.state THEN
                IF NEW.state='ACTIVE' THEN
                    IF current_user<>'conceptflowai_app' OR OLD.state NOT IN ('DRAFT','PAUSED')
                        OR NEW.authorized_at IS NULL OR NEW.expires_at<=public.connection_clock()
                        OR NEW.revocation_generation<>OLD.revocation_generation
                        OR NOT public.connection_activation_authorized(NEW) THEN
                        RAISE EXCEPTION 'Activation requires a new exact review' USING
            ERRCODE='42501'; END IF;
                ELSIF NEW.state IN ('PAUSED','REVOKED','NEEDS_AUTH') THEN
                    IF NEW.revocation_generation<>OLD.revocation_generation+1 OR
                        (current_user='conceptflowai_connection_worker' AND
            NEW.state<>'NEEDS_AUTH') THEN
                        RAISE EXCEPTION 'Pausing or revocation must fence prior leases' USING
            ERRCODE='42501'; END IF;
                ELSE RAISE EXCEPTION 'Invalid connection transition' USING ERRCODE='23514'; END IF;
            ELSIF NEW.revocation_generation<>OLD.revocation_generation THEN
                RAISE EXCEPTION 'Generation changes require a revocation transition' USING
            ERRCODE='42501';
            END IF;
            IF NEW.cursor IS DISTINCT FROM OLD.cursor THEN
                SELECT * INTO job FROM public.source_import_jobs
                    WHERE id=NULLIF(current_setting('connection.job_id',true),'')::uuid;
                IF current_user<>'conceptflowai_connection_worker' OR job.connection_id<>OLD.id
                    OR job.cursor_before IS DISTINCT FROM OLD.cursor
                    OR job.cursor_after IS DISTINCT FROM NEW.cursor
                    OR NOT (public.connection_current_job_authorized(job.id) OR
                        current_setting('connection.finished_job_id',true)=job.id::text) THEN
                    RAISE EXCEPTION 'Cursor requires its current successful job' USING
            ERRCODE='42501'; END IF;
                IF NEW.cursor->>'source_identity'<>NEW.source_identity OR (OLD.cursor IS NOT NULL
            AND
                    (NEW.cursor->>'uidvalidity'<>OLD.cursor->>'uidvalidity' OR
                     (NEW.cursor->>'next_uid')::bigint<(OLD.cursor->>'next_uid')::bigint)) THEN
                    RAISE EXCEPTION 'Cursor cannot change source or rewind' USING ERRCODE='42501';
            END IF;
            END IF;
            RETURN NEW;
        END $$
        """,
        helper=False,
        callers=(),
    )
    _install(
        "connection_job_snapshot_guard()",
        """
CREATE FUNCTION connection_job_snapshot_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$
        DECLARE c public.source_connections; admitted boolean; BEGIN
            PERFORM
            pg_advisory_xact_lock_shared(hashtextextended('connection-identity-authority-v1',0));
            admitted=public.workspace_write_active(OLD.workspace_id);
            IF (to_jsonb(NEW)-ARRAY['state','state_version','attempts','capacity_held',
            'request_day',
                'reservation_state','dispatched_at','cursor_after','page_items','page_started',
                'started_uids','completed_uids','inflight_uid','file_count','total_bytes',
            'error_code',
                'lease_token','lease_expires_at','lease_epoch','worker_id','updated_at',
            'finished_at'])
                IS DISTINCT FROM
            (to_jsonb(OLD)-ARRAY['state','state_version','attempts','capacity_held',
                'request_day','reservation_state','dispatched_at','cursor_after','page_items',
            'page_started',
                'started_uids','completed_uids','inflight_uid','file_count','total_bytes',
            'error_code',
                'lease_token','lease_expires_at','lease_epoch','worker_id','updated_at',
            'finished_at']) THEN
                RAISE EXCEPTION 'Import acceptance scope is immutable' USING ERRCODE='42501'; END
            IF;
            IF OLD.state IN ('SUCCEEDED','FAILED','CANCELLED','NEEDS_ATTENTION') AND NEW IS
            DISTINCT FROM OLD THEN
                RAISE EXCEPTION 'Terminal imports are immutable' USING ERRCODE='42501'; END IF;
            IF NEW.state_version<OLD.state_version OR NEW.state_version>OLD.state_version+1
                OR (NEW.state<>OLD.state AND NEW.state_version<>OLD.state_version+1) THEN
                RAISE EXCEPTION 'Invalid import version' USING ERRCODE='23514'; END IF;
            IF OLD.dispatched_at IS NOT NULL AND
                (NEW.dispatched_at IS DISTINCT FROM OLD.dispatched_at OR NEW.request_day IS
            DISTINCT FROM OLD.request_day
                    OR NEW.reservation_state<>'CHARGED') THEN
                RAISE EXCEPTION 'Dispatched quota charge cannot reset or change day' USING
            ERRCODE='42501'; END IF;
            IF OLD.reservation_state='CHARGED' AND NEW.reservation_state<>'CHARGED' THEN
                RAISE EXCEPTION 'Unknown request charge is permanent' USING ERRCODE='42501'; END IF;
            IF NEW.state<>OLD.state AND NOT (
                (OLD.state='QUEUED' AND NEW.state IN
            ('RUNNING','FAILED','CANCELLED','NEEDS_ATTENTION')) OR
                (OLD.state='RUNNING' AND NEW.state IN
            ('WAITING_SCAN','FAILED','CANCELLED','NEEDS_ATTENTION')) OR
                (OLD.state='WAITING_SCAN' AND NEW.state IN
            ('FINALIZING','FAILED','CANCELLED','NEEDS_ATTENTION')) OR
                (OLD.state='FINALIZING' AND NEW.state IN
            ('WAITING_SCAN','SUCCEEDED','FAILED','CANCELLED','NEEDS_ATTENTION'))
            ) THEN RAISE EXCEPTION 'Invalid import transition' USING ERRCODE='23514'; END IF;
            SELECT * INTO c FROM public.source_connections WHERE id=OLD.connection_id;
            IF NEW.state IN ('RUNNING','FINALIZING') AND NEW.state<>OLD.state THEN
                IF NOT admitted OR NOT public.connection_authorized(c.id)
                    OR c.state_version<>OLD.connection_version OR
            c.revocation_generation<>OLD.revocation_generation
                    OR c.scope_hash<>OLD.scope_hash OR NEW.lease_epoch<>OLD.lease_epoch+1
                    OR NEW.lease_token IS NULL OR NEW.lease_expires_at<=public.connection_clock()
                    OR
            NEW.lease_expires_at>LEAST(NEW.expires_at,c.expires_at,
            public.connection_clock()+interval '60 seconds')
                    OR (NEW.state='RUNNING' AND (OLD.attempts<>0 OR NEW.attempts<>1))
                    OR (NEW.state='FINALIZING' AND NEW.attempts<>OLD.attempts) THEN
                    RAISE EXCEPTION 'Import claim requires current source authority' USING
            ERRCODE='42501'; END IF;
            ELSE
                IF (NEW.cursor_after IS DISTINCT FROM OLD.cursor_after OR NEW.page_items IS
            DISTINCT FROM OLD.page_items
                    OR NEW.page_started<>OLD.page_started OR NEW.started_uids IS DISTINCT FROM
            OLD.started_uids
                    OR NEW.completed_uids IS DISTINCT FROM OLD.completed_uids OR
            NEW.file_count<>OLD.file_count
                    OR NEW.total_bytes<>OLD.total_bytes OR NEW.dispatched_at IS DISTINCT FROM
            OLD.dispatched_at
                    OR (NEW.inflight_uid IS NOT NULL AND NEW.inflight_uid IS DISTINCT FROM
            OLD.inflight_uid)
                    OR (NEW.lease_expires_at IS NOT NULL AND NEW.lease_expires_at IS DISTINCT FROM
            OLD.lease_expires_at))
                    AND NOT public.connection_current_job_authorized(OLD.id) THEN
                    RAISE EXCEPTION 'Import writes require the exact live lease' USING
            ERRCODE='42501'; END IF;
            END IF;
            IF NEW.dispatched_at IS DISTINCT FROM OLD.dispatched_at THEN
                IF OLD.state<>'RUNNING' OR NEW.request_day<>(public.connection_clock() AT TIME
            ZONE 'UTC')::date
                    OR NEW.reservation_state<>'CHARGED' OR NOT admitted THEN
                    RAISE EXCEPTION 'Dispatch must charge its first UTC day before IO' USING
            ERRCODE='42501'; END IF;
            END IF;
            IF NOT OLD.page_started AND NEW.page_started THEN
                IF OLD.state<>'RUNNING' OR OLD.dispatched_at IS NULL THEN
                    RAISE EXCEPTION 'Provider page requires a charged current lease'
                        USING ERRCODE='42501'; END IF;
            END IF;
            IF OLD.page_started AND NOT NEW.page_started THEN
                RAISE EXCEPTION 'Page reservation cannot reset' USING ERRCODE='42501'; END IF;
            IF OLD.page_items IS NULL AND NEW.page_items IS NOT NULL THEN
                IF NOT OLD.page_started OR OLD.state<>'RUNNING' OR NEW.cursor_after IS NULL
                    OR NEW.cursor_after->>'source_identity' IS DISTINCT FROM c.source_identity
                    OR (NEW.cursor_after->>'uidvalidity')::bigint NOT BETWEEN 1 AND 4294967295
                    OR (NEW.cursor_after->>'next_uid')::bigint NOT BETWEEN 1 AND 4294967296 THEN
                    RAISE EXCEPTION 'Provider result requires its reserved source page'
                        USING ERRCODE='42501'; END IF;
            END IF;
            IF OLD.page_items IS NOT NULL AND (NEW.page_items IS DISTINCT FROM OLD.page_items
                OR NEW.cursor_after IS DISTINCT FROM OLD.cursor_after) THEN
                RAISE EXCEPTION 'Provider page and candidate cursor are immutable'
                    USING ERRCODE='42501'; END IF;
            IF NOT OLD.started_uids<@NEW.started_uids OR NOT OLD.completed_uids<@NEW.completed_uids
                OR NOT NEW.completed_uids<@NEW.started_uids THEN
                RAISE EXCEPTION 'Import read checkpoints are monotone' USING ERRCODE='42501'; END
            IF;
            IF NEW.state='SUCCEEDED' AND OLD.state<>'SUCCEEDED' THEN
                IF OLD.state<>'FINALIZING' OR NOT public.connection_current_job_authorized(OLD.id)
                    OR NOT OLD.page_started OR OLD.inflight_uid IS NOT NULL OR OLD.cursor_after IS
            NULL
                    OR EXISTS(SELECT 1 FROM jsonb_array_elements(OLD.page_items) p
                        WHERE NOT NEW.completed_uids @> jsonb_build_array((p->>'uid')::bigint))
                    OR EXISTS(SELECT 1 FROM public.source_import_job_files l JOIN
            public.source_import_files f
                        ON f.id=l.file_id WHERE l.job_id=OLD.id AND f.state NOT IN
            ('ENROLLED','REJECTED')) THEN
                    RAISE EXCEPTION 'Completion requires every UID and scanned receipt' USING
            ERRCODE='42501'; END IF;
                PERFORM set_config('connection.finished_job_id',OLD.id::text,true);
            END IF;
            RETURN NEW;
        END $$
        """,
        helper=False,
        callers=(),
    )
    _install(
        "connection_file_snapshot_guard()",
        """
CREATE FUNCTION connection_file_snapshot_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$
        DECLARE j public.source_import_jobs; BEGIN
            IF NEW.artifact_ref_id IS NULL AND OLD.artifact_ref_id IS NOT NULL AND
                (to_jsonb(NEW)-'artifact_ref_id')=(to_jsonb(OLD)-'artifact_ref_id') THEN RETURN
            NEW; END IF;
            IF (to_jsonb(NEW)-ARRAY['object_version_id','state','input_item_id','error_code']) IS
            DISTINCT FROM
                (to_jsonb(OLD)-ARRAY['object_version_id','state','input_item_id','error_code'])
                OR OLD.state IN ('ENROLLED','REJECTED') OR
                (OLD.object_version_id IS NOT NULL AND NEW.object_version_id IS DISTINCT FROM
            OLD.object_version_id) THEN
                RAISE EXCEPTION 'Canonical import receipt cannot change' USING ERRCODE='42501';
            END IF;
            SELECT * INTO j FROM public.source_import_jobs WHERE
            id=NULLIF(current_setting('connection.job_id',true),'')::uuid;
            IF NOT public.connection_current_job_authorized(j.id) OR NOT EXISTS(
                SELECT 1 FROM public.source_import_job_files l WHERE l.job_id=j.id AND
            l.file_id=OLD.id) THEN
                RAISE EXCEPTION 'Receipt mutation requires exact current job lease' USING
            ERRCODE='42501'; END IF;
            IF NEW.state='SCAN_PENDING' AND (OLD.state<>'STAGING' OR j.state<>'RUNNING' OR
            NEW.object_version_id IS NULL) THEN
                RAISE EXCEPTION 'Only current reading can bind an upload' USING ERRCODE='42501';
            END IF;
            IF NEW.state<>'ENROLLED' AND NEW.input_item_id IS NOT NULL THEN
                RAISE EXCEPTION 'Only an enrolled receipt may bind an input item'
                    USING ERRCODE='42501'; END IF;
            IF NEW.state IN ('ENROLLED','REJECTED') AND (OLD.state<>'SCAN_PENDING' OR
            j.state<>'FINALIZING') THEN
                RAISE EXCEPTION 'Only a current finalizer can settle a scanned receipt' USING
            ERRCODE='42501'; END IF;
            RETURN NEW;
        END $$
        """,
        helper=False,
        callers=(),
    )
    _install(
        "connection_artifact_bind_guard()",
        """
CREATE FUNCTION connection_artifact_bind_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN
            IF current_user='conceptflowai_connection_worker' THEN
                IF OLD.origin<>'UPLOAD' OR OLD.state<>'UPLOADING' OR NEW.state<>'SCAN_PENDING'
                    OR NEW.object_version_id IS NULL OR OLD.object_version_id IS NOT NULL
                    OR (to_jsonb(NEW)-ARRAY['state','object_version_id']) IS DISTINCT FROM
                        (to_jsonb(OLD)-ARRAY['state','object_version_id']) THEN
                    RAISE EXCEPTION 'Connection workers can only bind their staged upload version'
                        USING ERRCODE='42501'; END IF;
            END IF;
            RETURN NEW;
        END $$
        """,
        helper=False,
        callers=(),
    )
    _install(
        "connection_cursor_committed()",
        """
CREATE FUNCTION connection_cursor_committed() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$
        DECLARE c public.source_connections; j public.source_import_jobs; BEGIN
            IF TG_TABLE_NAME='source_connections' THEN
                IF NEW.cursor IS NOT DISTINCT FROM OLD.cursor THEN RETURN NEW; END IF;
                SELECT * INTO c FROM public.source_connections WHERE id=NEW.id;
                SELECT * INTO j FROM public.source_import_jobs
                    WHERE id=NULLIF(current_setting('connection.finished_job_id',true),'')::uuid;
            ELSE
                IF NEW.state<>'SUCCEEDED' OR OLD.state='SUCCEEDED' THEN RETURN NEW; END IF;
                SELECT * INTO j FROM public.source_import_jobs WHERE id=NEW.id;
                SELECT * INTO c FROM public.source_connections WHERE id=j.connection_id;
            END IF;
            IF j.id IS NULL OR j.state<>'SUCCEEDED' OR j.connection_id<>c.id
                OR c.cursor IS DISTINCT FROM j.cursor_after
                OR current_setting('connection.finished_job_id',true) IS DISTINCT FROM j.id::text
                OR j.cursor_after->>'source_identity'<>c.source_identity THEN
                RAISE EXCEPTION 'Cursor and successful import must commit atomically' USING
            ERRCODE='23514'; END IF;
            RETURN NEW;
        END $$
        """,
        helper=False,
        callers=(),
    )
    _install(
        "connection_receipt_committed()",
        """
CREATE FUNCTION connection_receipt_committed() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE f public.source_import_files; a public.artifacts; BEGIN
            IF TG_TABLE_NAME='artifacts' THEN
                SELECT * INTO f FROM public.source_import_files WHERE artifact_id=NEW.id;
                IF NOT FOUND THEN RETURN NEW; END IF;
            ELSE
                SELECT * INTO f FROM public.source_import_files WHERE id=NEW.id;
            END IF;
            IF f.artifact_ref_id IS NULL THEN RETURN NEW; END IF;
            SELECT id,workspace_id,owner_user_id,origin,profile,state,object_key,file_name,
            media_type,
                expected_size_bytes,expected_sha256,object_version_id,verified_sha256,
            verified_size_bytes,
                preview,expires_at,upload_expires_at,created_at
                INTO a.id,a.workspace_id,a.owner_user_id,a.origin,a.profile,a.state,a.object_key,
                a.file_name,a.media_type,a.expected_size_bytes,a.expected_sha256,
            a.object_version_id,
                a.verified_sha256,a.verified_size_bytes,a.preview,a.expires_at,
            a.upload_expires_at,a.created_at
                FROM public.artifacts WHERE id=f.artifact_ref_id;
            IF a.id IS NULL OR a.id<>f.artifact_id OR a.workspace_id<>f.workspace_id
                OR a.owner_user_id<>f.owner_user_id OR a.origin<>'UPLOAD'
                OR a.expected_sha256<>f.sha256 OR a.expected_size_bytes<>f.size_bytes
                OR a.media_type<>f.media_type OR a.file_name<>f.file_name
                OR a.object_version_id IS DISTINCT FROM f.object_version_id
                OR (f.state='STAGING' AND a.state<>'UPLOADING') THEN
                RAISE EXCEPTION 'Imported artifact and canonical receipt must commit together'
                    USING ERRCODE='23514'; END IF;
            IF f.state='ENROLLED' AND NOT EXISTS(SELECT 1 FROM public.input_items i
                WHERE i.id=f.input_item_id AND i.workspace_id=f.workspace_id
                    AND i.owner_user_id=f.owner_user_id AND i.collection_id=f.collection_id
                    AND i.artifact_id=f.artifact_id AND i.artifact_ref_id=f.artifact_id
                    AND i.artifact_version_id=f.object_version_id AND i.artifact_sha256=f.sha256
                    AND i.artifact_size_bytes=f.size_bytes AND i.media_type=f.media_type) THEN
                RAISE EXCEPTION 'Enrolled receipt requires its exact immutable collection item'
                    USING ERRCODE='23514'; END IF;
            RETURN NEW;
        END $$
        """,
        helper=True,
        callers=(),
    )
    _install(
        "connection_quota_guard()",
        """
CREATE FUNCTION connection_quota_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN
            PERFORM
            pg_advisory_xact_lock_shared(hashtextextended('connection-identity-authority-v1',0));
            IF TG_TABLE_NAME='connection_request_windows' THEN
                IF ROW(NEW.workspace_id,NEW.policy_id,NEW.day) IS DISTINCT FROM
            ROW(OLD.workspace_id,OLD.policy_id,OLD.day)
                    OR NEW.daily_limit>OLD.daily_limit OR
            NEW.charged_unknown_requests<OLD.charged_unknown_requests THEN
                    RAISE EXCEPTION 'Request policy/day and conservative charges cannot reset'
                        USING ERRCODE='42501'; END IF;
                IF NOT public.workspace_write_active(NEW.workspace_id) AND
                    (NEW.reserved_requests>OLD.reserved_requests OR
            NEW.charged_unknown_requests>OLD.charged_unknown_requests) THEN
                    RAISE EXCEPTION 'Fenced work cannot reserve or dispatch requests' USING
            ERRCODE='42501'; END IF;
            ELSE
                IF NEW.workspace_id<>OLD.workspace_id OR (NEW.active_imports>OLD.active_imports
                    AND NOT public.workspace_write_active(NEW.workspace_id)) THEN
                    RAISE EXCEPTION 'Fenced work cannot claim import capacity' USING
            ERRCODE='42501'; END IF;
            END IF;
            RETURN NEW;
        END $$
        """,
        helper=False,
        callers=(),
    )
    _install(
        "connection_request_accounting_committed()",
        """
CREATE FUNCTION connection_request_accounting_committed() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE scope uuid; policy text; period date; reserved bigint; charged bigint;
            expected_reserved bigint; expected_charged bigint;
        BEGIN
            scope=NEW.workspace_id;
            IF TG_TABLE_NAME='source_import_jobs' THEN
                period=NEW.request_day;
                SELECT policy_id INTO policy FROM public.source_connections WHERE
            id=NEW.connection_id;
            ELSE period=NEW.day; policy=NEW.policy_id; END IF;
            IF period IS NULL THEN RETURN NEW; END IF;
            SELECT reserved_requests,charged_unknown_requests INTO reserved,charged
                FROM public.connection_request_windows WHERE workspace_id=scope AND
            policy_id=policy AND day=period;
            SELECT COALESCE(sum(j.request_allowance) FILTER(WHERE
            j.reservation_state='RESERVED'),0),
                COALESCE(sum(j.request_allowance) FILTER(WHERE j.reservation_state='CHARGED'),0)
                INTO expected_reserved,expected_charged FROM public.source_import_jobs j
                JOIN public.source_connections c ON c.id=j.connection_id
                WHERE j.workspace_id=scope AND c.policy_id=policy AND j.request_day=period;
            IF reserved IS NULL OR reserved<>expected_reserved OR charged<>expected_charged THEN
                RAISE EXCEPTION
            'Import quota accounting must commit with its durable request bundle'
                    USING ERRCODE='23514'; END IF;
            RETURN NEW;
        END $$
        """,
        helper=True,
        callers=(),
    )
    _install(
        "connection_capacity_committed()",
        """
CREATE FUNCTION connection_capacity_committed() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE actual integer; expected bigint; BEGIN
            SELECT active_imports INTO actual FROM public.connection_workspace_capacity
                WHERE workspace_id=NEW.workspace_id;
            SELECT count(*) INTO expected FROM public.source_import_jobs
                WHERE workspace_id=NEW.workspace_id AND capacity_held;
            IF actual IS NULL OR actual<>expected THEN
                RAISE EXCEPTION 'Import capacity must match its durable accepted jobs'
                    USING ERRCODE='23514'; END IF;
            RETURN NEW;
        END $$
        """,
        helper=True,
        callers=(),
    )
    _install(
        "connection_file_counters_committed()",
        """
CREATE FUNCTION connection_file_counters_committed() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE j public.source_import_jobs; c public.source_connections;
    expected_count bigint; expected_bytes bigint;
BEGIN
    IF TG_TABLE_NAME='source_import_jobs' THEN
        SELECT * INTO j FROM public.source_import_jobs WHERE id=NEW.id;
    ELSE SELECT * INTO j FROM public.source_import_jobs WHERE id=NEW.job_id; END IF;
    SELECT * INTO c FROM public.source_connections WHERE id=j.connection_id;
    SELECT count(*),COALESCE(sum(f.size_bytes),0) INTO expected_count,expected_bytes
        FROM public.source_import_job_files l JOIN public.source_import_files f ON f.id=l.file_id
        WHERE l.job_id=j.id;
    IF expected_count<>j.file_count OR expected_bytes<>j.total_bytes
        OR expected_bytes>c.max_import_bytes OR expected_count>100
        OR EXISTS(SELECT 1 FROM public.source_import_job_files l
            JOIN public.source_import_files f ON f.id=l.file_id WHERE l.job_id=j.id
            GROUP BY f.uid HAVING count(*)>20)
        OR (j.page_items IS NOT NULL AND jsonb_array_length(j.page_items)>c.max_messages_per_import)
        OR jsonb_array_length(j.started_uids)>c.max_messages_per_import
        OR jsonb_array_length(j.completed_uids)>c.max_messages_per_import THEN
        RAISE EXCEPTION 'Import counters must match bounded canonical receipt links'
            USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$
        """,
        helper=True,
        callers=(),
    )


def _revocation_functions() -> None:
    _install(
        "connection_identity_statement_lock()",
        """
CREATE FUNCTION connection_identity_statement_lock() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN
            PERFORM pg_advisory_xact_lock(hashtextextended('connection-identity-authority-v1',0));
            RETURN NULL;
        END $$
        """,
        helper=False,
        callers=(),
    )
    _install(
        "connection_identity_permanent_revoke()",
        """
CREATE FUNCTION connection_identity_permanent_revoke() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE actor uuid; scope uuid; BEGIN
            IF TG_TABLE_NAME='users' THEN
                IF TG_OP='UPDATE' AND (NEW.active OR NOT OLD.active) THEN RETURN NEW; END IF;
                actor=OLD.id; scope=NULL;
            ELSE
                IF TG_OP='UPDATE' AND NEW.role IS NOT DISTINCT FROM OLD.role THEN RETURN NEW; END
            IF;
                actor=OLD.user_id; scope=OLD.workspace_id;
            END IF;
            UPDATE public.source_connections SET state='REVOKED',state_version=state_version+1,
                revocation_generation=revocation_generation+1,
            error_code='SOURCE_AUTHORIZATION_REVOKED',
                updated_at=public.connection_clock()
                WHERE owner_user_id=actor AND (scope IS NULL OR workspace_id=scope) AND
            state<>'REVOKED';
            IF TG_OP='DELETE' THEN RETURN OLD; END IF;
            RETURN NEW;
        END $$
        """,
        helper=True,
        callers=(),
    )


def _replace_operations_plan(*, include_connections: bool) -> None:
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
    tables = (*existing, *TABLES) if include_connections else existing
    counts = ",".join(
        f"'{table}',(SELECT count(*) FROM public.{table} WHERE workspace_id=scope)"
        for table in tables
    )
    imports = (
        (
            ",'source_import_jobs',(SELECT count(*) FROM public.source_import_jobs "
            "WHERE workspace_id=scope "
            "AND state IN ('QUEUED','RUNNING','WAITING_SCAN','FINALIZING'))"
        )
        if include_connections
        else ""
    )
    deadline = (
        ",(SELECT max(lease_expires_at) FROM public.source_import_jobs WHERE workspace_id=scope)"
        if include_connections
        else ""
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
    # Import receipts and unknown request accounting are audit records. Never
    # discard them as an implicit rollback of a live installation.
    op.execute("LOCK TABLE " + ",".join(TABLES) + " IN ACCESS EXCLUSIVE MODE")
    for table in TABLES:
        op.execute(
            f"DO $$ BEGIN IF EXISTS(SELECT 1 FROM {table}) THEN RAISE EXCEPTION "
            "'Cannot downgrade retained connection history' USING ERRCODE='23514'; END IF; END $$"
        )
    _replace_operations_plan(include_connections=False)
    for table in ("users", "memberships"):
        for trigger in (
            "connection_identity_permanent_revoke",
            "connection_identity_statement_lock",
        ):
            op.execute(f"DROP TRIGGER {trigger} ON {table}")
    for trigger in ("connection_receipt_committed", "connection_artifact_bind_guard"):
        op.execute(f"DROP TRIGGER {trigger} ON artifacts")
    for table, policy in (
        ("memberships", "memberships_connection_projection"),
        ("input_collections", "input_collections_connection_projection"),
        ("input_items", "input_items_connection_projection"),
        ("input_items", "input_items_connection_enroll"),
        ("artifacts", "artifacts_connection_projection"),
        ("artifacts", "artifacts_connection_stage"),
        ("artifacts", "artifacts_connection_read"),
        ("artifacts", "artifacts_connection_bind"),
    ):
        op.execute(f"DROP POLICY {policy} ON {table}")
    for role in (WORKER, HELPER):
        op.execute(f"DROP POLICY workspaces_connection_{role} ON workspaces")
        op.execute(f"REVOKE ALL ON artifacts,input_items FROM {role}")
        op.execute(f"REVOKE SELECT(id,lifecycle_state,lifecycle_version) ON workspaces FROM {role}")
        op.execute(
            f"REVOKE EXECUTE ON FUNCTION workspace_active(uuid),"
            f"workspace_write_active(uuid) FROM {role}"
        )
    # REVOKE ALL(table) does not revoke separate column grants.
    op.execute(
        f"REVOKE SELECT(id,state,object_version_id,created_at),"
        f"UPDATE(state,object_version_id) ON artifacts FROM {WORKER}"
    )
    op.execute(
        f"REVOKE SELECT(id,workspace_id,owner_user_id,origin,profile,state,"
        f"object_key,created_at,error_code,file_name,media_type,"
        f"expected_size_bytes,expected_sha256,object_version_id,"
        f"verified_sha256,verified_size_bytes,preview,expires_at,"
        f"upload_expires_at) ON artifacts FROM {HELPER}"
    )
    op.execute(
        f"REVOKE SELECT(id,workspace_id,owner_user_id,collection_id,"
        f"artifact_id,artifact_ref_id,artifact_version_id,artifact_sha256,"
        f"artifact_size_bytes,media_type,state) ON input_items FROM {HELPER}"
    )
    op.execute(
        f"REVOKE SELECT(id,workspace_id,owner_user_id,state,policy_version,"
        f"policy_hash,source_format,required_columns,sheet_name,header_row,"
        f"max_size_bytes) ON input_collections FROM {HELPER}"
    )
    op.execute(f"REVOKE SELECT(id,active) ON users FROM {HELPER}")
    op.execute(f"REVOKE SELECT(workspace_id,user_id,role) ON memberships FROM {HELPER}")
    op.execute("DROP POLICY source_import_files_worker_stage ON source_import_files")
    op.execute("DROP POLICY source_import_files_worker_finish ON source_import_files")
    op.execute("DROP POLICY connection_request_windows_owner ON connection_request_windows")
    for function in (
        "connection_item_insert_authorized(public.input_items)",
        "connection_file_insert_authorized(public.source_import_files)",
        "connection_activation_authorized(public.source_connections)",
    ):
        op.execute(f"DROP FUNCTION {function}")
    # Table-owned triggers disappear with their tables; remove composite types
    # only after their helper signatures have been removed above.
    for table in (
        "source_import_job_files",
        "source_import_files",
        "source_import_jobs",
        "source_connections",
        "connection_request_windows",
        "connection_workspace_capacity",
    ):
        op.execute(f"DROP TABLE {table}")
    for function in (
        "connection_identity_permanent_revoke()",
        "connection_identity_statement_lock()",
        "connection_artifact_bind_guard()",
        "connection_receipt_committed()",
        "connection_cursor_committed()",
        "connection_capacity_committed()",
        "connection_file_counters_committed()",
        "connection_request_accounting_committed()",
        "connection_quota_guard()",
        "connection_file_snapshot_guard()",
        "connection_job_snapshot_guard()",
        "connection_snapshot_guard()",
        "connection_job_scan_ready(uuid)",
        "connection_import_item_count(uuid,uuid)",
        "connection_import_artifact(uuid,uuid,uuid)",
        "connection_import_collection(uuid,uuid)",
        "connection_current_job_authorized(uuid)",
        "connection_job_authorized(uuid,uuid)",
        "connection_lock_authority(uuid)",
        "connection_authorized(uuid)",
        "connection_replacement_authorized(uuid,uuid,uuid)",
        "connection_retry_authorized(uuid,uuid,uuid,uuid)",
        "connection_clock()",
    ):
        op.execute(f"DROP FUNCTION {function}")
