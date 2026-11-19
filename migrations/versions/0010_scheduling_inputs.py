"""Recurring authority and transactional fresh input assignments.

Revision ID: 0010_scheduling_inputs
Revises: 0009_xlsx_uploads
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0010_scheduling_inputs"
down_revision: str | None = "0009_xlsx_uploads"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = (
    "input_collections",
    "input_items",
    "schedule_bindings",
    "schedule_occurrences",
    "run_input_assignments",
)
ACTOR = "NULLIF(current_setting('app.user_id',true),'')::uuid"


def upgrade() -> None:
    op.execute("""
CREATE TABLE input_collections (
	id UUID NOT NULL,
	workspace_id UUID NOT NULL,
	owner_user_id UUID NOT NULL,
	name VARCHAR(200) NOT NULL,
	source_format VARCHAR(10) NOT NULL,
	required_columns JSONB NOT NULL,
	sheet_name VARCHAR(200),
	header_row INTEGER NOT NULL,
	max_size_bytes INTEGER NOT NULL,
	policy_version INTEGER NOT NULL,
	policy_hash VARCHAR(64) NOT NULL,
	state VARCHAR(20) NOT NULL,
	state_version INTEGER NOT NULL,
	idempotency_key VARCHAR(200) NOT NULL,
	request_hash VARCHAR(64) NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_input_collections_owner UNIQUE (workspace_id, owner_user_id, id),
	CONSTRAINT uq_input_collections_command UNIQUE (workspace_id, owner_user_id, idempotency_key),
	CONSTRAINT ck_input_collections_state CHECK (state IN ('ACTIVE','PAUSED') AND
            state_version>0 AND
            policy_version=1),
	CONSTRAINT ck_input_collections_format CHECK (source_format IN ('csv','xlsx') AND max_size_bytes
            BETWEEN 1 AND 26214400),
	CONSTRAINT ck_input_collections_selection CHECK ((source_format='csv' AND sheet_name IS NULL AND
            header_row=1) OR (source_format='xlsx' AND sheet_name IS NOT NULL AND
            char_length(sheet_name) BETWEEN 1 AND 31 AND header_row BETWEEN 1 AND 20)),
	CONSTRAINT ck_input_collections_hash CHECK (policy_hash ~ '^[0-9a-f]{64}$' AND request_hash ~
            '^[0-9a-f]{64}$'),
	CONSTRAINT ck_input_collections_columns CHECK (jsonb_typeof(required_columns)='array' AND
            jsonb_array_length(required_columns)<=200),
	FOREIGN KEY(workspace_id) REFERENCES workspaces (id) ON DELETE CASCADE,
	FOREIGN KEY(owner_user_id) REFERENCES users (id)
)
    """)
    op.execute("""
CREATE TABLE input_items (
	id UUID NOT NULL,
	workspace_id UUID NOT NULL,
	owner_user_id UUID NOT NULL,
	collection_id UUID NOT NULL,
	artifact_ref_id UUID,
	artifact_id UUID NOT NULL,
	artifact_version_id VARCHAR(1024) NOT NULL,
	artifact_sha256 VARCHAR(64) NOT NULL,
	artifact_size_bytes INTEGER NOT NULL,
	media_type VARCHAR(128) NOT NULL,
	columns JSONB NOT NULL,
	row_count INTEGER NOT NULL,
	state VARCHAR(20) NOT NULL,
	state_version INTEGER NOT NULL,
	reserved_run_id UUID,
	error_code VARCHAR(64),
	consumed_at TIMESTAMP WITH TIME ZONE,
	idempotency_key VARCHAR(200) NOT NULL,
	request_hash VARCHAR(64) NOT NULL,
	finalized_at TIMESTAMP WITH TIME ZONE NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_input_items_workspace UNIQUE (workspace_id, id),
	CONSTRAINT uq_input_items_artifact UNIQUE (collection_id, artifact_id),
	CONSTRAINT uq_input_items_command UNIQUE (collection_id, idempotency_key),
	CONSTRAINT fk_input_items_collection FOREIGN KEY(workspace_id, owner_user_id, collection_id)
            REFERENCES input_collections (workspace_id, owner_user_id, id) ON DELETE CASCADE,
	CONSTRAINT ck_input_items_state CHECK (state IN
            ('AVAILABLE','RESERVED','CONSUMED','QUARANTINED','NEEDS_ATTENTION') AND
            state_version>0),
	CONSTRAINT ck_input_items_receipt CHECK (artifact_sha256 ~ '^[0-9a-f]{64}$' AND request_hash ~
            '^[0-9a-f]{64}$' AND artifact_size_bytes BETWEEN 1 AND 26214400),
	CONSTRAINT ck_input_items_rows CHECK (row_count BETWEEN 0 AND 10000),
	FOREIGN KEY(artifact_ref_id) REFERENCES artifacts (id) ON DELETE SET NULL
)
    """)
    op.execute(
        "CREATE INDEX ix_input_items_fifo ON input_items (collection_id, state, finalized_at, id)"
    )
    op.execute("""
CREATE TABLE schedule_bindings (
	id UUID NOT NULL,
	workspace_id UUID NOT NULL,
	owner_user_id UUID NOT NULL,
	workflow_id UUID NOT NULL,
	revision INTEGER NOT NULL,
	execution_hash VARCHAR(64) NOT NULL,
	collection_id UUID NOT NULL,
	collection_policy_version INTEGER NOT NULL,
	collection_policy_hash VARCHAR(64) NOT NULL,
	misfire_grace_seconds INTEGER NOT NULL,
	run_timeout_seconds INTEGER NOT NULL,
	max_active_runs INTEGER NOT NULL,
	max_artifact_bytes INTEGER NOT NULL,
	source_node_id VARCHAR(100) NOT NULL,
	input_pointer VARCHAR(300) NOT NULL,
	recurrence JSONB NOT NULL,
	scope_hash VARCHAR(64) NOT NULL,
	state VARCHAR(20) NOT NULL,
	state_version INTEGER NOT NULL,
	next_due_at TIMESTAMP WITH TIME ZONE,
	authorized_at TIMESTAMP WITH TIME ZONE,
	error_code VARCHAR(64),
	idempotency_key VARCHAR(200) NOT NULL,
	request_hash VARCHAR(64) NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_schedule_bindings_owner UNIQUE (workspace_id, owner_user_id, id),
	CONSTRAINT uq_schedule_bindings_command UNIQUE (workspace_id, owner_user_id, idempotency_key),
	CONSTRAINT fk_schedule_bindings_collection FOREIGN KEY(workspace_id, owner_user_id,
            collection_id) REFERENCES input_collections (workspace_id, owner_user_id, id),
	CONSTRAINT fk_schedule_bindings_revision FOREIGN KEY(workspace_id, workflow_id, revision)
            REFERENCES workflow_revisions (workspace_id, workflow_id, revision),
	CONSTRAINT ck_schedule_bindings_state CHECK (state IN
            ('DRAFT','ACTIVE','PAUSED','NEEDS_ATTENTION') AND state_version>0 AND
            collection_policy_version=1),
	CONSTRAINT ck_schedule_bindings_hash CHECK (execution_hash ~ '^[0-9a-f]{64}$' AND
            collection_policy_hash ~ '^[0-9a-f]{64}$' AND scope_hash ~ '^[0-9a-f]{64}$' AND
            request_hash ~ '^[0-9a-f]{64}$'),
	CONSTRAINT ck_schedule_bindings_recurrence CHECK (jsonb_typeof(recurrence)='object' AND
            octet_length(recurrence::text)<=4096),
	CONSTRAINT ck_schedule_bindings_active CHECK (state<>'ACTIVE' OR (next_due_at IS NOT NULL AND
            authorized_at IS NOT NULL)),
	CONSTRAINT ck_schedule_bindings_limits CHECK (misfire_grace_seconds BETWEEN 0 AND 900 AND
            run_timeout_seconds BETWEEN 1 AND 1800 AND
            max_active_runs BETWEEN 1 AND 10 AND max_artifact_bytes BETWEEN 1 AND 104857600),
	FOREIGN KEY(workspace_id) REFERENCES workspaces (id) ON DELETE CASCADE,
	FOREIGN KEY(owner_user_id) REFERENCES users (id)
)
    """)
    op.execute(
        "CREATE INDEX ix_schedule_bindings_due ON schedule_bindings (state, next_due_at, id)"
    )
    op.execute("""
CREATE TABLE schedule_occurrences (
	id UUID NOT NULL,
	workspace_id UUID NOT NULL,
	owner_user_id UUID NOT NULL,
	binding_id UUID NOT NULL,
	binding_version INTEGER NOT NULL,
	scheduled_for TIMESTAMP WITH TIME ZONE NOT NULL,
	state VARCHAR(20) NOT NULL,
	skipped_count INTEGER NOT NULL,
	error_code VARCHAR(64),
	run_id UUID,
	item_id UUID,
	snapshot JSONB NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_schedule_occurrence_slot UNIQUE (binding_id, scheduled_for),
	CONSTRAINT uq_schedule_occurrence_run UNIQUE (run_id),
	CONSTRAINT fk_schedule_occurrence_binding FOREIGN KEY(workspace_id, owner_user_id, binding_id)
            REFERENCES schedule_bindings (workspace_id, owner_user_id, id),
	CONSTRAINT ck_schedule_occurrence_state CHECK (state IN ('ADMITTING','ACCEPTED','SKIPPED') AND
            binding_version>0 AND skipped_count>=0),
	CONSTRAINT ck_schedule_occurrence_snapshot CHECK (jsonb_typeof(snapshot)='object' AND
            octet_length(snapshot::text)<=16384),
	FOREIGN KEY(run_id) REFERENCES runs (id) DEFERRABLE INITIALLY DEFERRED,
	FOREIGN KEY(item_id) REFERENCES input_items (id)
)
    """)
    op.execute(
        "CREATE INDEX ix_schedule_occurrences_history ON schedule_occurrences "
        "(binding_id, scheduled_for, id)"
    )
    op.execute("""
CREATE TABLE run_input_assignments (
	id UUID NOT NULL,
	workspace_id UUID NOT NULL,
	owner_user_id UUID NOT NULL,
	collection_id UUID NOT NULL,
	item_id UUID NOT NULL,
	occurrence_id UUID NOT NULL,
	run_id UUID NOT NULL,
	source_node_id VARCHAR(100) NOT NULL,
    input_pointer VARCHAR(300) NOT NULL,
	source_snapshot JSONB NOT NULL,
	consumption_receipt JSONB NOT NULL,
	reserved_at TIMESTAMP WITH TIME ZONE NOT NULL,
	consumed_at TIMESTAMP WITH TIME ZONE,
	released_at TIMESTAMP WITH TIME ZONE,
	released_by UUID,
	PRIMARY KEY (id),
	CONSTRAINT uq_run_input_assignment_run UNIQUE (run_id),
	CONSTRAINT ck_run_input_assignment_disposition CHECK (consumed_at IS NULL OR
            released_at IS NULL),
	CONSTRAINT ck_run_input_assignment_receipts CHECK (jsonb_typeof(source_snapshot)='object' AND
            jsonb_typeof(consumption_receipt)='object' AND
            octet_length(source_snapshot::text)<=16384 AND
            octet_length(consumption_receipt::text)<=32768),
	FOREIGN KEY(workspace_id) REFERENCES workspaces (id) ON DELETE CASCADE,
	FOREIGN KEY(owner_user_id) REFERENCES users (id),
	FOREIGN KEY(collection_id) REFERENCES input_collections (id),
	FOREIGN KEY(item_id) REFERENCES input_items (id),
	FOREIGN KEY(occurrence_id) REFERENCES schedule_occurrences (id),
	FOREIGN KEY(run_id) REFERENCES runs (id) DEFERRABLE INITIALLY DEFERRED,
	FOREIGN KEY(released_by) REFERENCES users (id)
)
    """)
    op.execute(
        "CREATE UNIQUE INDEX uq_run_input_assignment_item ON run_input_assignments "
        "(item_id) WHERE released_at IS NULL"
    )
    # All tables remain actor-private for authenticated application connections.
    # The scheduler owns no source table and cannot assume app/runtime roles.
    op.execute(
        "GRANT USAGE ON SCHEMA public TO "
        "conceptflowai_scheduler_worker,conceptflowai_scheduler_authorizer"
    )
    for table in TABLES:
        owner = (
            f"owner_user_id={ACTOR} AND "
            f"(NULLIF(current_setting('app.workspace_id',true),'') IS NULL "
            f"OR workspace_id=NULLIF(current_setting('app.workspace_id',true),'')::uuid) "
            f"AND EXISTS(SELECT 1 FROM memberships m JOIN users u "
            f"ON u.id=m.user_id WHERE m.workspace_id={table}.workspace_id AND "
            f"m.user_id={ACTOR} AND u.active)"
        )
        edit = owner + (
            f" AND EXISTS(SELECT 1 FROM memberships m WHERE m.workspace_id={table}.workspace_id "
            f"AND m.user_id={ACTOR} AND m.role IN ('owner','admin','builder'))"
        )
        op.execute(f"REVOKE ALL ON TABLE {table} FROM PUBLIC")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"GRANT SELECT ON TABLE {table} TO conceptflowai_app,conceptflowai_scheduler_worker"
        )
        op.execute(
            f"CREATE POLICY {table}_owner_read ON {table} FOR SELECT TO "
            f"conceptflowai_app USING({owner})"
        )
        op.execute(
            f"CREATE POLICY {table}_scheduler_read ON {table} FOR SELECT TO "
            f"conceptflowai_scheduler_worker USING(true)"
        )
        if table in ("input_collections", "schedule_bindings", "input_items"):
            extra = ""
            if table == "input_collections":
                extra = " AND state='ACTIVE' AND state_version=1 AND policy_version=1"
            elif table == "schedule_bindings":
                extra = (
                    " AND state='DRAFT' AND state_version=1 AND authorized_at IS NULL AND "
                    "next_due_at IS NULL"
                )
            else:
                extra = (
                    " AND state='AVAILABLE' AND state_version=1 AND reserved_run_id IS NULL "
                    "AND consumed_at IS NULL AND error_code IS NULL AND EXISTS(SELECT 1 FROM "
                    "artifacts a JOIN input_collections c ON c.id=input_items.collection_id "
                    "WHERE a.id=input_items.artifact_id AND a.id=input_items.artifact_ref_id "
                    "AND a.workspace_id=input_items.workspace_id AND "
                    "a.owner_user_id=input_items.owner_user_id "
                    "AND c.workspace_id=input_items.workspace_id AND "
                    "c.owner_user_id=input_items.owner_user_id "
                    "AND c.state='ACTIVE' AND a.origin='UPLOAD' AND a.state='READY' "
                    "AND a.expires_at>clock_timestamp() AND "
                    "a.object_version_id=input_items.artifact_version_id "
                    "AND a.verified_sha256=input_items.artifact_sha256 "
                    "AND a.verified_size_bytes=input_items.artifact_size_bytes "
                    "AND a.media_type=input_items.media_type AND "
                    "a.verified_size_bytes<=c.max_size_bytes "
                    "AND ((c.source_format='csv' AND a.profile='csv-upload-v1') OR "
                    "(c.source_format='xlsx' AND a.profile='xlsx-upload-v1')))"
                )
            op.execute(f"GRANT INSERT ON {table} TO conceptflowai_app")
            op.execute(
                f"CREATE POLICY {table}_owner_create ON {table} FOR INSERT TO "
                f"conceptflowai_app WITH CHECK({edit}{extra})"
            )
        columns = {
            "input_collections": "state,state_version,updated_at",
            "schedule_bindings": (
                "state,state_version,next_due_at,authorized_at,error_code,updated_at"
            ),
            "input_items": "state,state_version,reserved_run_id,error_code,updated_at",
            "run_input_assignments": "released_at,released_by",
        }.get(table)
        if columns:
            op.execute(f"GRANT UPDATE({columns}) ON {table} TO conceptflowai_app")
            op.execute(
                f"CREATE POLICY {table}_owner_update ON {table} FOR UPDATE TO "
                f"conceptflowai_app USING({edit}) WITH CHECK({edit})"
            )
    for table, columns in (
        ("schedule_bindings", "state,state_version,next_due_at,error_code,updated_at"),
        ("input_items", "state,state_version,reserved_run_id,error_code,updated_at"),
        ("schedule_occurrences", "state,error_code,run_id,item_id"),
    ):
        op.execute(f"GRANT UPDATE({columns}) ON {table} TO conceptflowai_scheduler_worker")
        op.execute(
            f"CREATE POLICY {table}_scheduler_update ON {table} FOR UPDATE TO "
            f"conceptflowai_scheduler_worker USING(true) WITH CHECK(true)"
        )
    occurrence_proof = (
        "EXISTS(SELECT 1 FROM schedule_bindings b WHERE b.id=schedule_occurrences.binding_id "
        "AND b.workspace_id=schedule_occurrences.workspace_id "
        "AND b.owner_user_id=schedule_occurrences.owner_user_id "
        f"AND schedule_occurrences.snapshot={_scope_sql('b')} "
        "AND ((schedule_occurrences.state='SKIPPED' AND schedule_occurrences.run_id IS NULL "
        "AND schedule_occurrences.item_id IS NULL AND b.state_version BETWEEN "
        "schedule_occurrences.binding_version AND schedule_occurrences.binding_version+1) "
        "OR (schedule_occurrences.state='ADMITTING' AND b.state='ACTIVE' "
        "AND b.state_version=schedule_occurrences.binding_version "
        "AND schedule_occurrences.run_id IS NOT NULL AND EXISTS(SELECT 1 FROM input_items i "
        "WHERE i.id=schedule_occurrences.item_id AND i.collection_id=b.collection_id "
        "AND i.owner_user_id=b.owner_user_id AND i.state='AVAILABLE'))))"
    )
    assignment_proof = (
        "EXISTS(SELECT 1 FROM schedule_occurrences o JOIN schedule_bindings b ON b.id=o.binding_id "
        "JOIN input_items i ON i.id=o.item_id JOIN input_collections c ON c.id=i.collection_id "
        "JOIN runs r ON r.id=o.run_id WHERE o.id=run_input_assignments.occurrence_id "
        "AND o.run_id=run_input_assignments.run_id AND o.item_id=run_input_assignments.item_id "
        "AND o.state IN ('ADMITTING','ACCEPTED') AND r.state='QUEUED' "
        "AND o.workspace_id=run_input_assignments.workspace_id "
        "AND o.owner_user_id=run_input_assignments.owner_user_id "
        "AND i.collection_id=run_input_assignments.collection_id "
        "AND b.source_node_id=run_input_assignments.source_node_id "
        "AND b.input_pointer=run_input_assignments.input_pointer "
        "AND run_input_assignments.consumed_at IS NULL "
        "AND run_input_assignments.released_at IS NULL "
        "AND run_input_assignments.released_by IS NULL "
        "AND run_input_assignments.consumption_receipt='{}'::jsonb "
        "AND run_input_assignments.source_snapshot=jsonb_build_object("
        "'artifact_id',i.artifact_id::text,'object_version_id',i.artifact_version_id,"
        "'sha256',i.artifact_sha256,'size_bytes',i.artifact_size_bytes,'media_type',i.media_type,"
        "'source_format',c.source_format,'sheet_name',c.sheet_name,'header_row',c.header_row,"
        "'policy_hash',c.policy_hash))"
    )
    for table, proof in (
        ("schedule_occurrences", occurrence_proof),
        ("run_input_assignments", assignment_proof),
    ):
        op.execute(f"GRANT INSERT ON {table} TO conceptflowai_scheduler_worker")
        op.execute(
            f"CREATE POLICY {table}_scheduler_create ON {table} FOR INSERT "
            f"TO conceptflowai_scheduler_worker WITH CHECK({proof})"
        )
    for table, columns in (
        ("input_items", "state,state_version,error_code,consumed_at,updated_at"),
        ("run_input_assignments", "consumed_at,consumption_receipt"),
    ):
        op.execute(f"GRANT SELECT,UPDATE({columns}) ON {table} TO conceptflowai_runtime_worker")
        op.execute(
            f"CREATE POLICY {table}_runtime ON {table} FOR ALL TO "
            f"conceptflowai_runtime_worker USING(true) WITH CHECK(true)"
        )

    # Aggregate-only broker: its NOLOGIN owner can read these columns, not raw
    # run payloads, identity addresses or artifacts. No identifier list is exposed.
    op.execute(
        "GRANT SELECT(workspace_id,workflow_id,state) ON runs TO conceptflowai_scheduler_authorizer"
    )
    op.execute(
        "GRANT SELECT(workspace_id) ON schedule_bindings TO conceptflowai_scheduler_authorizer"
    )
    op.execute(
        "CREATE POLICY runs_schedule_aggregate ON runs FOR SELECT TO "
        "conceptflowai_scheduler_authorizer USING(true)"
    )
    op.execute(
        "CREATE POLICY schedule_bindings_aggregate ON schedule_bindings FOR SELECT "
        "TO conceptflowai_scheduler_authorizer USING(true)"
    )
    op.execute(
        "GRANT SELECT(workspace_id,user_id,role) ON memberships TO "
        "conceptflowai_scheduler_authorizer"
    )
    op.execute("GRANT SELECT(id,active) ON users TO conceptflowai_scheduler_authorizer")
    op.execute(
        "CREATE POLICY memberships_schedule_aggregate ON memberships FOR SELECT TO "
        "conceptflowai_scheduler_authorizer USING(true)"
    )
    op.execute("""
        CREATE FUNCTION scheduling_workflow_busy(workspace uuid,workflow uuid) RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
            SELECT EXISTS(SELECT 1 FROM public.runs WHERE workspace_id=workspace
                AND workflow_id=workflow AND state IN ('QUEUED','RUNNING','CANCEL_REQUESTED'))
        $$
    """)
    op.execute("""
        CREATE FUNCTION scheduling_binding_count(workspace uuid) RETURNS bigint
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
            SELECT count(*) FROM public.schedule_bindings WHERE workspace_id=workspace AND
                (session_user='conceptflowai_scheduler_worker' OR EXISTS(
                    SELECT 1 FROM public.memberships m JOIN public.users u ON u.id=m.user_id
                    WHERE m.workspace_id=workspace AND
            m.user_id=NULLIF(current_setting('app.user_id',true),'')::uuid
                    AND u.active AND m.role IN ('owner','admin','builder')))
        $$
    """)
    for function in ("scheduling_workflow_busy(uuid,uuid)", "scheduling_binding_count(uuid)"):
        op.execute(f"ALTER FUNCTION {function} OWNER TO conceptflowai_scheduler_authorizer")
        op.execute(f"REVOKE ALL ON FUNCTION {function} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {function} TO conceptflowai_scheduler_worker")
    op.execute("GRANT EXECUTE ON FUNCTION scheduling_binding_count(uuid) TO conceptflowai_app")
    # Source projections are restricted to bindings this worker may admit. It
    # cannot read drafts, auth sessions, provider connections or object-store data.
    op.execute("GRANT SELECT(id,active) ON users TO conceptflowai_scheduler_worker")
    op.execute(
        "GRANT SELECT(workspace_id,user_id,role) ON memberships TO conceptflowai_scheduler_worker"
    )
    op.execute(
        "CREATE POLICY memberships_scheduler ON memberships FOR SELECT TO "
        "conceptflowai_scheduler_worker USING(true)"
    )
    op.execute("GRANT SELECT ON workflow_revisions TO conceptflowai_scheduler_worker")
    op.execute(
        "CREATE POLICY workflow_revisions_scheduler ON workflow_revisions FOR "
        "SELECT TO conceptflowai_scheduler_worker USING(EXISTS(SELECT 1 FROM "
        "schedule_bindings b JOIN memberships m ON m.workspace_id=b.workspace_id "
        "AND m.user_id=b.owner_user_id JOIN users u ON u.id=m.user_id "
        "WHERE u.active AND m.role IN ('owner','admin','builder') "
        "AND b.workflow_id=workflow_revisions.workflow_id AND"
        " b.revision=workflow_revisions.revision AND "
        "b.workspace_id=workflow_revisions.workspace_id AND b.state='ACTIVE'))"
    )
    op.execute(
        "GRANT "
        "SELECT(id,workspace_id,owner_user_id,state,expires_at,object_key,object_version_id,verified_sha256,verified_size_bytes,media_type,origin,profile)"
        " ON artifacts TO conceptflowai_scheduler_worker"
    )
    op.execute(
        "CREATE POLICY artifacts_scheduler ON artifacts FOR SELECT TO "
        "conceptflowai_scheduler_worker USING(EXISTS(SELECT 1 FROM input_items i "
        "JOIN input_collections c ON c.id=i.collection_id JOIN schedule_bindings b "
        "ON b.collection_id=c.id JOIN memberships m ON m.workspace_id=b.workspace_id "
        "AND m.user_id=b.owner_user_id JOIN users u ON u.id=m.user_id "
        "WHERE u.active AND m.role IN ('owner','admin','builder') "
        "AND i.artifact_ref_id=artifacts.id AND "
        "i.workspace_id=artifacts.workspace_id AND "
        "i.owner_user_id=artifacts.owner_user_id AND "
        "b.owner_user_id=i.owner_user_id AND b.state='ACTIVE' AND "
        "c.state='ACTIVE'))"
    )
    op.execute(
        "GRANT SELECT,INSERT,UPDATE(active_runs) ON runtime_workspace_capacity TO "
        "conceptflowai_scheduler_worker"
    )
    op.execute(
        "CREATE POLICY runtime_capacity_scheduler ON runtime_workspace_capacity FOR"
        " ALL TO conceptflowai_scheduler_worker USING(EXISTS(SELECT 1 FROM "
        "schedule_bindings b WHERE "
        "b.workspace_id=runtime_workspace_capacity.workspace_id AND "
        "b.state='ACTIVE')) WITH CHECK(EXISTS(SELECT 1 FROM schedule_bindings b "
        "WHERE b.workspace_id=runtime_workspace_capacity.workspace_id AND "
        "b.state='ACTIVE'))"
    )
    # Every runtime row must belong to a prepared, current approved occurrence.
    # The run INSERT independently compares the full immutable published snapshot
    # and exact one-file input receipt; scheduler SQL cannot invent a graph/input.
    approved = f"""
        EXISTS(SELECT 1 FROM schedule_occurrences o
            JOIN schedule_bindings b ON b.id=o.binding_id
            JOIN input_collections c ON c.id=b.collection_id
            JOIN input_items i ON i.id=o.item_id
            JOIN workflow_revisions v ON v.workflow_id=b.workflow_id AND v.revision=b.revision
                AND v.workspace_id=b.workspace_id
            JOIN memberships m ON m.workspace_id=b.workspace_id AND m.user_id=b.owner_user_id
            JOIN users u ON u.id=m.user_id
            WHERE o.run_id=runs.id AND o.state='ADMITTING' AND b.state='ACTIVE'
            AND o.workspace_id=b.workspace_id AND o.owner_user_id=b.owner_user_id
            AND o.binding_version=b.state_version
            AND o.snapshot={_scope_sql("b")}
            AND c.state='ACTIVE' AND c.owner_user_id=b.owner_user_id
            AND c.policy_hash=b.collection_policy_hash AND
            c.policy_version=b.collection_policy_version
            AND m.role IN ('owner','admin','builder') AND u.active
            AND i.collection_id=c.id AND i.state='AVAILABLE' AND i.owner_user_id=b.owner_user_id
            AND runs.workspace_id=b.workspace_id AND runs.workflow_id=b.workflow_id
            AND runs.revision=b.revision AND runs.initiator_user_id=b.owner_user_id
            AND runs.definition=v.definition AND runs.definition_hash=v.definition_hash
            AND runs.execution_hash=v.execution_hash AND b.execution_hash=v.execution_hash
            AND runs.pinned_dependencies=v.pinned_dependencies
            AND runs.inputs=jsonb_build_object(replace(replace(substr(b.input_pointer,2),'~1',
            '/'),'~0','~'),i.artifact_id::text)
            AND jsonb_array_length(runs.artifact_snapshots)=1
            AND runs.artifact_snapshots->0->>'artifact_id'=i.artifact_id::text
            AND runs.artifact_snapshots->0->>'object_version_id'=i.artifact_version_id
            AND runs.artifact_snapshots->0->>'sha256'=i.artifact_sha256
            AND (runs.artifact_snapshots->0->>'size_bytes')::bigint=i.artifact_size_bytes
            AND runs.expires_at<=runs.created_at+make_interval(secs=>b.run_timeout_seconds)
            AND runs.max_attempts=(v.definition->'policy'->>'max_attempts')::int
            AND NOT scheduling_workflow_busy(b.workspace_id,b.workflow_id)
            AND runs.idempotency_key='schedule:'||replace(o.id::text,'-','')
            AND EXISTS(SELECT 1 FROM artifacts a WHERE a.id=i.artifact_ref_id
                AND a.state='READY' AND a.expires_at>clock_timestamp()
                AND a.object_version_id=i.artifact_version_id AND
            a.verified_sha256=i.artifact_sha256
                AND a.verified_size_bytes=i.artifact_size_bytes))
    """
    op.execute("GRANT SELECT,INSERT ON runs TO conceptflowai_scheduler_worker")
    op.execute(
        "CREATE POLICY runs_scheduler_read ON runs FOR SELECT TO "
        "conceptflowai_scheduler_worker USING(EXISTS(SELECT 1 FROM "
        "schedule_occurrences o WHERE o.run_id=runs.id))"
    )
    op.execute(
        "CREATE POLICY runs_scheduler_admit ON runs FOR INSERT TO "
        "conceptflowai_scheduler_worker WITH CHECK(state='QUEUED' AND "
        "state_version=1 AND outputs IS NULL AND error_code IS NULL AND started_at "
        "IS NULL AND finished_at IS NULL AND " + approved + ")"
    )
    for table in ("run_steps", "runtime_outbox", "run_events", "artifact_references"):
        scope = (
            f"EXISTS(SELECT 1 FROM schedule_occurrences o JOIN runs r ON "
            f"r.id=o.run_id WHERE o.run_id={table}.run_id AND "
            f"o.workspace_id={table}.workspace_id AND o.state='ADMITTING')"
        )
        if table == "artifact_references":
            scope += (
                " AND EXISTS(SELECT 1 FROM schedule_occurrences o JOIN input_items i ON "
                "i.id=o.item_id JOIN runs r ON r.id=o.run_id WHERE "
                "o.run_id=artifact_references.run_id AND "
                "artifact_references.artifact_id=i.artifact_id AND "
                "artifact_references.required_until<=r.expires_at)"
            )
        op.execute(f"GRANT SELECT,INSERT ON {table} TO conceptflowai_scheduler_worker")
        op.execute(
            f"CREATE POLICY {table}_scheduler ON {table} FOR ALL TO "
            f"conceptflowai_scheduler_worker USING({scope}) WITH CHECK({scope})"
        )
    _guards()


def _guards() -> None:
    op.execute("""
        CREATE FUNCTION scheduling_snapshot_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN
        IF TG_TABLE_NAME='input_collections' THEN
            IF (to_jsonb(NEW)-ARRAY['state','state_version','updated_at']) IS DISTINCT FROM
                (to_jsonb(OLD)-ARRAY['state','state_version','updated_at']) THEN
                RAISE EXCEPTION 'Collection policy is immutable' USING ERRCODE='42501';
            END IF;
        ELSIF TG_TABLE_NAME='schedule_bindings' THEN
            IF (to_jsonb(NEW)-ARRAY['state','state_version','next_due_at','authorized_at',
            'error_code','updated_at'])
                IS DISTINCT FROM
            (to_jsonb(OLD)-ARRAY['state','state_version','next_due_at','authorized_at',
            'error_code','updated_at']) THEN
                RAISE EXCEPTION 'Schedule authority is immutable' USING ERRCODE='42501';
            END IF;
            IF current_user='conceptflowai_scheduler_worker' AND
                (NEW.authorized_at IS DISTINCT FROM OLD.authorized_at OR
                (NEW.state='ACTIVE' AND OLD.state<>'ACTIVE')) THEN
                RAISE EXCEPTION 'Scheduler cannot grant authority' USING ERRCODE='42501';
            END IF;
        ELSIF TG_TABLE_NAME='input_items' THEN
            IF (to_jsonb(NEW)-ARRAY['artifact_ref_id','state','state_version','reserved_run_id',
            'error_code','consumed_at','updated_at'])
                IS DISTINCT FROM
            (to_jsonb(OLD)-ARRAY['artifact_ref_id','state','state_version','reserved_run_id',
            'error_code','consumed_at','updated_at'])
                OR (NEW.artifact_ref_id IS DISTINCT FROM OLD.artifact_ref_id AND
            NEW.artifact_ref_id IS NOT NULL) THEN
                RAISE EXCEPTION 'Input receipt is immutable' USING ERRCODE='42501';
            END IF;
            IF NEW.state='RESERVED' AND OLD.state='AVAILABLE' AND
                (current_user<>'conceptflowai_scheduler_worker' OR NOT EXISTS(
                    SELECT 1 FROM public.schedule_occurrences o JOIN public.runs r ON r.id=o.run_id
                    WHERE o.run_id=NEW.reserved_run_id AND o.item_id=OLD.id
                    AND o.workspace_id=OLD.workspace_id AND o.owner_user_id=OLD.owner_user_id
                    AND o.state IN ('ADMITTING','ACCEPTED') AND r.state='QUEUED')) THEN
                RAISE EXCEPTION 'Reservation requires admitted occurrence' USING ERRCODE='42501';
            END IF;
            IF NEW.state IN ('CONSUMED','QUARANTINED') AND NEW.state IS DISTINCT FROM OLD.state
                AND current_user<>'conceptflowai_runtime_worker' THEN
                RAISE EXCEPTION 'Only runtime can consume or quarantine inputs' USING
            ERRCODE='42501';
            END IF;
            IF NEW.state='QUARANTINED' AND OLD.state<>'QUARANTINED' AND NOT EXISTS(
                SELECT 1 FROM public.run_input_assignments ra JOIN public.run_steps rs
                    ON rs.run_id=ra.run_id AND rs.node_id=ra.source_node_id
                WHERE ra.item_id=OLD.id AND ra.run_id=OLD.reserved_run_id AND ra.released_at IS NULL
                    AND rs.state='FAILED' AND rs.error_code=NEW.error_code
                    AND rs.error_code ~ '^(CSV_|XLSX_)'
                    AND rs.error_code NOT IN ('XLSX_TIMEOUT','XLSX_RESOURCE_MONITOR_FAILED',
                        'XLSX_PARSER_FAILED','XLSX_MEMORY_LIMIT_EXCEEDED')) THEN
                RAISE EXCEPTION 'Input quarantine requires source failure' USING ERRCODE='42501';
            END IF;
            IF NEW.state='CONSUMED' AND OLD.state<>'CONSUMED' AND NOT EXISTS(
                SELECT 1 FROM public.run_input_assignments ra JOIN public.run_steps rs
                    ON rs.run_id=ra.run_id AND rs.node_id=ra.source_node_id
                    JOIN public.step_attempts sa ON sa.step_id=rs.id AND
            sa.attempt_number=rs.attempts
                    JOIN public.artifacts ga ON ga.id::text=rs.output->>'table_artifact'
                WHERE ra.item_id=OLD.id AND ra.run_id=OLD.reserved_run_id AND ra.released_at IS NULL
                    AND rs.state='SUCCEEDED' AND sa.state='SUCCEEDED' AND NEW.consumed_at IS NOT
            NULL
                    AND ga.state='READY' AND ga.profile='table-json-v1'
                    AND ga.generated_run_id=ra.run_id AND ga.generated_step_id=rs.id
                    AND ga.generated_attempt_id=sa.id) THEN
                RAISE EXCEPTION 'Input consumption requires source result' USING ERRCODE='42501';
            END IF;
            IF OLD.state IN ('CONSUMED','QUARANTINED') AND
                (to_jsonb(NEW)-'artifact_ref_id') IS DISTINCT FROM
            (to_jsonb(OLD)-'artifact_ref_id') THEN
                RAISE EXCEPTION 'Consumed or quarantined inputs cannot replay' USING
            ERRCODE='42501';
            END IF;
            IF current_user='conceptflowai_app' AND NEW.state IS DISTINCT FROM OLD.state
                AND NOT ((OLD.state='RESERVED' AND NEW.state='NEEDS_ATTENTION' AND EXISTS(SELECT 1
            FROM public.runs r WHERE r.id=OLD.reserved_run_id AND r.state='CANCELLED')) OR
            (OLD.state='NEEDS_ATTENTION' AND NEW.state='AVAILABLE'
                    AND EXISTS(SELECT 1 FROM public.run_input_assignments a
                        WHERE a.item_id=OLD.id AND a.run_id=OLD.reserved_run_id AND a.released_at
            IS NOT NULL))) THEN
                RAISE EXCEPTION 'Input app transition requires fenced release' USING
            ERRCODE='42501';
            END IF;
            IF NEW.state IS DISTINCT FROM OLD.state AND NOT (
                (OLD.state='AVAILABLE'  AND NEW.state IN ('RESERVED','NEEDS_ATTENTION')) OR
                (OLD.state='RESERVED' AND NEW.state IN
            ('CONSUMED','QUARANTINED','NEEDS_ATTENTION')) OR
                (OLD.state='NEEDS_ATTENTION' AND NEW.state='AVAILABLE' AND
            current_user='conceptflowai_app')
            ) THEN RAISE EXCEPTION 'Invalid input transition' USING ERRCODE='23514'; END IF;
        ELSIF TG_TABLE_NAME='schedule_occurrences' THEN
            IF (to_jsonb(NEW)-ARRAY['state','error_code','run_id','item_id']) IS DISTINCT FROM
                (to_jsonb(OLD)-ARRAY['state','error_code','run_id','item_id']) OR
            OLD.state<>'ADMITTING' THEN
                RAISE EXCEPTION 'Occurrence is immutable' USING ERRCODE='42501';
            END IF;
        ELSE
            IF (to_jsonb(NEW)-ARRAY['consumed_at','consumption_receipt','released_at',
            'released_by'])
                IS DISTINCT FROM
            (to_jsonb(OLD)-ARRAY['consumed_at','consumption_receipt','released_at','released_by'])
                OR OLD.consumed_at IS NOT NULL OR OLD.released_at IS NOT NULL THEN
                RAISE EXCEPTION 'Assignment receipt is immutable' USING ERRCODE='42501';
            END IF;
            IF NEW.released_at IS NOT NULL AND NOT EXISTS(SELECT 1 FROM public.runs r
                WHERE r.id=OLD.run_id AND r.state IN ('FAILED','CANCELLED','EXPIRED')
                AND NOT EXISTS(SELECT 1 FROM public.run_steps s WHERE s.run_id=r.id
                    AND s.node_id=OLD.source_node_id AND s.state='SUCCEEDED')) THEN
                RAISE EXCEPTION 'Only a stopped unconsumed input can release' USING ERRCODE='42501';
            END IF;
            IF NEW.consumed_at IS NOT NULL AND (current_user<>'conceptflowai_runtime_worker'
                OR NOT EXISTS(SELECT 1 FROM public.run_steps s JOIN public.step_attempts a
                    ON a.step_id=s.id AND a.attempt_number=s.attempts
                    WHERE s.run_id=OLD.run_id AND s.node_id=OLD.source_node_id AND
            s.state='SUCCEEDED'
                    AND a.state='SUCCEEDED' AND a.id::text=NEW.consumption_receipt->>'attempt_id'
                    AND
            s.output->>'table_artifact'=NEW.consumption_receipt->>'table_artifact_id')) THEN
                RAISE EXCEPTION 'Consumption requires committed source success' USING
            ERRCODE='42501';
            END IF;
        END IF;
        IF TG_TABLE_NAME IN ('input_collections','schedule_bindings','input_items') THEN
            IF NEW.state_version<OLD.state_version OR NEW.state_version>OLD.state_version+1 OR
                (NEW.state IS DISTINCT FROM OLD.state AND
                    NEW.state_version<>OLD.state_version+1) THEN
                RAISE EXCEPTION 'Invalid scheduling version' USING ERRCODE='23514';
            END IF;
        END IF;
        RETURN NEW;
        END $$
    """)
    op.execute("REVOKE ALL ON FUNCTION scheduling_snapshot_guard() FROM PUBLIC")
    for table in TABLES:
        op.execute(
            f"CREATE TRIGGER {table}_snapshot_guard BEFORE UPDATE ON {table} FOR EACH "
            f"ROW EXECUTE FUNCTION scheduling_snapshot_guard()"
        )


def downgrade() -> None:
    # A rollback must not erase source-consumption/release history. Disposable
    # migration tests with empty tables can still validate a full rollback.
    op.execute("LOCK TABLE " + ",".join(TABLES) + " IN ACCESS EXCLUSIVE MODE")
    for table in TABLES:
        op.execute(
            f"DO $$ BEGIN IF EXISTS(SELECT 1 FROM {table}) THEN RAISE EXCEPTION "
            f"'Cannot downgrade retained scheduling history' USING ERRCODE='23514'; "
            f"END IF; END $$"
        )
    for table in ("run_steps", "runtime_outbox", "run_events", "artifact_references"):
        op.execute(f"DROP POLICY {table}_scheduler ON {table}")
    for table, policy in (
        ("runs", "runs_scheduler_read"),
        ("runs", "runs_scheduler_admit"),
        ("runs", "runs_schedule_aggregate"),
        ("memberships", "memberships_schedule_aggregate"),
        ("memberships", "memberships_scheduler"),
        ("workflow_revisions", "workflow_revisions_scheduler"),
        ("artifacts", "artifacts_scheduler"),
        ("runtime_workspace_capacity", "runtime_capacity_scheduler"),
    ):
        op.execute(f"DROP POLICY {policy} ON {table}")
    op.execute(
        "REVOKE ALL ON "
        "runs,run_steps,runtime_outbox,run_events,artifact_references,runtime_workspace_capacity,workflow_revisions,artifacts,users,memberships"
        " FROM conceptflowai_scheduler_worker"
    )
    op.execute("REVOKE ALL ON runs,users,memberships FROM conceptflowai_scheduler_authorizer")
    op.execute(
        "REVOKE SELECT(id,active) ON users FROM "
        "conceptflowai_scheduler_worker,conceptflowai_scheduler_authorizer"
    )
    op.execute(
        "REVOKE SELECT(workspace_id,user_id,role) ON memberships FROM "
        "conceptflowai_scheduler_worker,conceptflowai_scheduler_authorizer"
    )
    op.execute(
        "REVOKE "
        "SELECT(id,workspace_id,owner_user_id,state,expires_at,object_key,object_version_id,verified_sha256,verified_size_bytes,media_type,origin,profile)"
        " ON artifacts FROM conceptflowai_scheduler_worker"
    )
    op.execute(
        "REVOKE UPDATE(active_runs) ON runtime_workspace_capacity FROM "
        "conceptflowai_scheduler_worker"
    )
    op.execute(
        "REVOKE SELECT(workspace_id,workflow_id,state) ON runs FROM "
        "conceptflowai_scheduler_authorizer"
    )
    op.execute("DROP FUNCTION scheduling_workflow_busy(uuid,uuid)")
    op.execute("DROP FUNCTION scheduling_binding_count(uuid)")
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE {table}")
    op.execute("DROP FUNCTION scheduling_snapshot_guard()")


def _scope_sql(alias: str) -> str:
    # Keep the admission proof byte-independent: JSONB compares the complete
    # approved field set, including the selected recurrence and bounded policy.
    identifiers = ("workspace_id", "owner_user_id", "workflow_id", "collection_id")
    values = [f"'{name}',{alias}.{name}::text" for name in identifiers]
    values.extend(
        f"'{name}',{alias}.{name}"
        for name in (
            "revision",
            "execution_hash",
            "collection_policy_version",
            "collection_policy_hash",
            "source_node_id",
            "input_pointer",
            "recurrence",
            "misfire_grace_seconds",
            "run_timeout_seconds",
            "max_active_runs",
            "max_artifact_bytes",
        )
    )
    values.extend(
        (
            "'selection_policy','fifo'",
            "'overlap_policy','skip'",
            "'misfire_policy','latest-within-grace-v1'",
        )
    )
    return "jsonb_build_object(" + ",".join(values) + ")"
