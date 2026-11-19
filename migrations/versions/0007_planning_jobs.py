"""Private planning jobs, fenced leases, retained payloads and workspace usage.

Revision ID: 0007_planning_jobs
Revises: 0006_generated_artifacts
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_planning_jobs"
down_revision: str | None = "0006_generated_artifacts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_USER = "NULLIF(current_setting('app.user_id', true), '')::uuid"
CURRENT_WORKSPACE = "NULLIF(current_setting('app.workspace_id', true), '')::uuid"

DDL = (
    """
        CREATE TABLE planning_budget_windows (
        workspace_id UUID NOT NULL,
        day DATE NOT NULL,
        policy_version VARCHAR(100) NOT NULL,
        token_limit BIGINT NOT NULL,
        cost_limit_microusd BIGINT,
        reserved_tokens BIGINT DEFAULT '0' NOT NULL,
        charged_tokens BIGINT DEFAULT '0' NOT NULL,
        reserved_cost_microusd BIGINT DEFAULT '0' NOT NULL,
        charged_cost_microusd BIGINT DEFAULT '0' NOT NULL,
        unknown_cost_attempts INTEGER DEFAULT '0' NOT NULL,
        blocked BOOLEAN DEFAULT false NOT NULL,
        PRIMARY KEY (workspace_id, day),
        CONSTRAINT ck_planning_budget_limits CHECK (token_limit > 0 AND (cost_limit_microusd IS
        NULL OR cost_limit_microusd > 0)),
        CONSTRAINT ck_planning_budget_counters CHECK (reserved_tokens >= 0 AND charged_tokens >=
        0 AND reserved_cost_microusd >= 0 AND charged_cost_microusd >= 0 AND
        unknown_cost_attempts >= 0),
        FOREIGN KEY(workspace_id) REFERENCES workspaces (id) ON DELETE CASCADE
        )
    """,
    """
        CREATE TABLE planning_jobs (
        id UUID NOT NULL,
        workspace_id UUID NOT NULL,
        actor_user_id UUID NOT NULL,
        budget_day DATE NOT NULL,
        workflow_id UUID NOT NULL,
        target_workflow_id UUID,
        expected_draft_edit_token VARCHAR(36),
        parent_job_id UUID,
        provider VARCHAR(100) NOT NULL,
        model VARCHAR(200) NOT NULL,
        policy_version VARCHAR(100) NOT NULL,
        prompt_version VARCHAR(100) NOT NULL,
        prompt_hash VARCHAR(64) NOT NULL,
        schema_hash VARCHAR(64) NOT NULL,
        catalog_hash VARCHAR(64) NOT NULL,
        context_hash VARCHAR(64) NOT NULL,
        input_hash VARCHAR(64) NOT NULL,
        input_metadata JSONB NOT NULL,
        consent_scope JSONB NOT NULL,
        idempotency_key VARCHAR(128) NOT NULL,
        request_hash VARCHAR(64) NOT NULL,
        state VARCHAR(16) DEFAULT 'QUEUED' NOT NULL,
        state_version INTEGER DEFAULT '1' NOT NULL,
        attempts INTEGER DEFAULT '0' NOT NULL,
        max_attempts INTEGER NOT NULL,
        timeout_seconds INTEGER NOT NULL,
        attempt_tokens BIGINT NOT NULL,
        attempt_cost_microusd BIGINT,
        reserved_tokens BIGINT NOT NULL,
        charged_tokens BIGINT DEFAULT '0' NOT NULL,
        reserved_cost_microusd BIGINT,
        charged_cost_microusd BIGINT,
        usage_anomaly BOOLEAN DEFAULT false NOT NULL,
        result_kind VARCHAR(20),
        result_hash VARCHAR(64),
        error_code VARCHAR(64),
        lease_epoch INTEGER DEFAULT '0' NOT NULL,
        lease_token UUID,
        lease_expires_at TIMESTAMP WITH TIME ZONE,
        hard_deadline_at TIMESTAMP WITH TIME ZONE,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        available_at TIMESTAMP WITH TIME ZONE NOT NULL,
        expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
        retain_until TIMESTAMP WITH TIME ZONE NOT NULL,
        started_at TIMESTAMP WITH TIME ZONE,
        finished_at TIMESTAMP WITH TIME ZONE,
        applied_at TIMESTAMP WITH TIME ZONE,
        applied_workflow_id UUID,
        applied_draft_edit_token VARCHAR(36),
        PRIMARY KEY (id),
        CONSTRAINT uq_planning_jobs_workspace_id UNIQUE (workspace_id, id),
        CONSTRAINT uq_planning_jobs_actor_id UNIQUE (workspace_id, actor_user_id, id),
        CONSTRAINT uq_planning_jobs_acceptance UNIQUE (workspace_id, actor_user_id,
        idempotency_key),
        CONSTRAINT fk_planning_jobs_budget FOREIGN KEY(workspace_id, budget_day) REFERENCES
        planning_budget_windows (workspace_id, day),
        CONSTRAINT fk_planning_jobs_target FOREIGN KEY(workspace_id, target_workflow_id)
        REFERENCES workflows (workspace_id, id),
        CONSTRAINT fk_planning_jobs_parent FOREIGN KEY(workspace_id, actor_user_id,
        parent_job_id) REFERENCES planning_jobs (workspace_id, actor_user_id, id),
        CONSTRAINT ck_planning_jobs_state CHECK (state IN
        ('QUEUED','RUNNING','SUCCEEDED','FAILED','CANCELLED')),
        CONSTRAINT ck_planning_jobs_kind CHECK (result_kind IS NULL OR result_kind IN
        ('CLARIFICATION','PROPOSAL','UNSUPPORTED','EXPLANATION')),
        CONSTRAINT ck_planning_jobs_target CHECK ((target_workflow_id IS NULL AND
        expected_draft_edit_token IS NULL) OR (target_workflow_id=workflow_id AND
        expected_draft_edit_token IS NOT NULL)),
        CONSTRAINT ck_planning_jobs_counts CHECK (state_version > 0 AND lease_epoch >= 0 AND
        attempts BETWEEN 0 AND max_attempts AND max_attempts BETWEEN 1 AND 3 AND timeout_seconds
        BETWEEN 1 AND 900),
        CONSTRAINT ck_planning_jobs_usage CHECK (attempt_tokens > 0 AND reserved_tokens >= 0 AND
        charged_tokens >= 0 AND (attempt_cost_microusd IS NULL OR attempt_cost_microusd > 0) AND
        (reserved_cost_microusd IS NULL OR reserved_cost_microusd >= 0) AND
        (charged_cost_microusd IS NULL OR charged_cost_microusd >= 0)),
        CONSTRAINT ck_planning_jobs_hashes CHECK (request_hash ~ '^[0-9a-f]{64}$' AND input_hash
        ~ '^[0-9a-f]{64}$' AND prompt_hash ~ '^[0-9a-f]{64}$' AND schema_hash ~ '^[0-9a-f]{64}$'
        AND catalog_hash ~ '^[0-9a-f]{64}$' AND context_hash ~ '^[0-9a-f]{64}$' AND (result_hash
        IS NULL OR result_hash ~ '^[0-9a-f]{64}$')),
        CONSTRAINT ck_planning_jobs_metadata CHECK (jsonb_typeof(input_metadata)='object' AND
        octet_length(input_metadata::text)<=16384 AND jsonb_typeof(consent_scope)='object' AND
        octet_length(consent_scope::text)<=16384),
        CONSTRAINT ck_planning_jobs_lease CHECK ((state='RUNNING' AND lease_token IS NOT NULL
        AND lease_expires_at IS NOT NULL AND hard_deadline_at IS NOT NULL) OR (state<>'RUNNING'
        AND lease_token IS NULL AND lease_expires_at IS NULL AND hard_deadline_at IS NULL)),
        CONSTRAINT ck_planning_jobs_success CHECK (state<>'SUCCEEDED' OR (result_kind IS NOT
        NULL AND result_hash IS NOT NULL AND error_code IS NULL AND finished_at IS NOT NULL)),
        CONSTRAINT ck_planning_jobs_application CHECK ((applied_at IS NULL AND
        applied_workflow_id IS NULL AND applied_draft_edit_token IS NULL) OR (applied_at IS NOT
        NULL AND applied_workflow_id=workflow_id AND applied_draft_edit_token IS NOT NULL AND
        state='SUCCEEDED' AND result_kind='PROPOSAL')),
        CONSTRAINT ck_planning_jobs_retention CHECK (expires_at>created_at AND
        retain_until>=expires_at AND retain_until<=created_at+interval '30 days'),
        FOREIGN KEY(workspace_id) REFERENCES workspaces (id) ON DELETE CASCADE,
        FOREIGN KEY(actor_user_id) REFERENCES users (id)
        )
    """,
    """
        CREATE INDEX ix_planning_jobs_claim ON planning_jobs (state, available_at, created_at)
    """,
    """
        CREATE INDEX ix_planning_jobs_lease ON planning_jobs (state, lease_expires_at)
    """,
    """
        CREATE INDEX ix_planning_jobs_owner ON planning_jobs (workspace_id, actor_user_id,
        created_at, id)
    """,
    """
        CREATE TABLE planning_payloads (
        job_id UUID NOT NULL,
        workspace_id UUID NOT NULL,
        input_payload JSONB NOT NULL,
        result JSONB,
        checkpoint JSONB,
        retain_until TIMESTAMP WITH TIME ZONE NOT NULL,
        PRIMARY KEY (job_id),
        CONSTRAINT fk_planning_payloads_job FOREIGN KEY(workspace_id, job_id) REFERENCES
        planning_jobs (workspace_id, id) ON DELETE CASCADE,
        CONSTRAINT ck_planning_payloads_size CHECK (jsonb_typeof(input_payload)='object' AND
        octet_length(input_payload::text)<=262144 AND (result IS NULL OR
        (jsonb_typeof(result)='object' AND octet_length(result::text)<=1048576))),
        CONSTRAINT ck_planning_payloads_checkpoint CHECK (checkpoint IS NULL OR
        (jsonb_typeof(checkpoint)='object' AND octet_length(checkpoint::text)<=262144))
        )
    """,
    """
        CREATE INDEX ix_planning_payloads_retention ON planning_payloads (retain_until)
    """,
    """
        CREATE TABLE planning_attempts (
        id UUID NOT NULL,
        workspace_id UUID NOT NULL,
        job_id UUID NOT NULL,
        number INTEGER NOT NULL,
        lease_epoch INTEGER NOT NULL,
        lease_token UUID NOT NULL,
        worker_id VARCHAR(100) NOT NULL,
        request_context_hash VARCHAR(64) NOT NULL,
        state VARCHAR(16) DEFAULT 'RUNNING' NOT NULL,
        settlement_state VARCHAR(16) DEFAULT 'RESERVED' NOT NULL,
        usage JSONB,
        charged_tokens BIGINT DEFAULT '0' NOT NULL,
        charged_cost_microusd BIGINT,
        cost_unknown BOOLEAN DEFAULT false NOT NULL,
        provider_request_id VARCHAR(255),
        error_code VARCHAR(64),
        started_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        dispatched_at TIMESTAMP WITH TIME ZONE,
        finished_at TIMESTAMP WITH TIME ZONE,
        PRIMARY KEY (id),
        CONSTRAINT fk_planning_attempts_job FOREIGN KEY(workspace_id, job_id) REFERENCES
        planning_jobs (workspace_id, id) ON DELETE CASCADE,
        CONSTRAINT uq_planning_attempts_number UNIQUE (job_id, number),
        CONSTRAINT ck_planning_attempts_context CHECK (request_context_hash ~ '^[0-9a-f]{64}$'),
        CONSTRAINT ck_planning_attempts_number CHECK (number BETWEEN 1 AND 3 AND lease_epoch>0),
        CONSTRAINT ck_planning_attempts_state CHECK (state IN
        ('RUNNING','SUCCEEDED','FAILED','CANCELLED','EXPIRED') AND settlement_state IN
        ('RESERVED','KNOWN','UNKNOWN')),
        CONSTRAINT ck_planning_attempts_usage CHECK (charged_tokens>=0 AND
        (charged_cost_microusd IS NULL OR charged_cost_microusd>=0) AND (usage IS NULL OR
        (jsonb_typeof(usage)='object' AND octet_length(usage::text)<=4096)))
        )
    """,
)


def upgrade() -> None:
    if not op.get_context().as_sql:
        row = (
            op.get_bind()
            .execute(
                sa.text(
                    "SELECT rolsuper,rolbypassrls,rolcreatedb,rolcreaterole FROM pg_roles "
                    "WHERE rolname='conceptflowai_planning_worker'"
                )
            )
            .first()
        )
        if row is None or any(row):
            raise RuntimeError("Provision the restricted planning worker role before migrating")
    for statement in DDL:
        op.execute(statement)
    tables = ("planning_budget_windows", "planning_jobs", "planning_payloads", "planning_attempts")
    for table in tables:
        op.execute(f"REVOKE ALL ON TABLE {table} FROM PUBLIC")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"GRANT SELECT ON TABLE {table} TO conceptflowai_app,conceptflowai_planning_worker"
        )
        op.execute(
            f"CREATE POLICY {table}_worker ON {table} FOR ALL "
            "TO conceptflowai_planning_worker USING(true) WITH CHECK(true)"
        )
        if table == "planning_jobs":
            owner = (
                f"actor_user_id={CURRENT_USER} AND ({CURRENT_WORKSPACE} IS NULL OR "
                f"workspace_id={CURRENT_WORKSPACE}) AND EXISTS(SELECT 1 FROM memberships "
                "JOIN users ON users.id=memberships.user_id WHERE "
                "memberships.workspace_id=planning_jobs.workspace_id "
                f"AND memberships.user_id={CURRENT_USER} "
                "AND users.active)"
            )
        elif table == "planning_budget_windows":
            owner = (
                f"({CURRENT_WORKSPACE} IS NULL OR workspace_id={CURRENT_WORKSPACE}) AND "
                "EXISTS(SELECT 1 FROM memberships JOIN users ON users.id=memberships.user_id "
                "WHERE memberships.workspace_id=planning_budget_windows.workspace_id "
                f"AND memberships.user_id={CURRENT_USER} "
                "AND users.active AND role IN ('owner','admin','builder'))"
            )
        else:
            owner = f"EXISTS(SELECT 1 FROM planning_jobs WHERE planning_jobs.id={table}.job_id "
            owner += f"AND planning_jobs.workspace_id={table}.workspace_id)"
        if table == "planning_jobs":
            op.execute(
                f"CREATE POLICY planning_jobs_owner_read ON planning_jobs "
                f"FOR SELECT TO conceptflowai_app USING({owner})"
            )
            op.execute(
                f"CREATE POLICY planning_jobs_owner_update ON planning_jobs "
                f"FOR UPDATE TO conceptflowai_app USING({owner}) WITH CHECK({owner})"
            )
            editor = (
                "EXISTS(SELECT 1 FROM memberships WHERE "
                "memberships.workspace_id=planning_jobs.workspace_id "
                f"AND memberships.user_id={CURRENT_USER} "
                "AND role IN ('owner','admin','builder'))"
            )
            initial = (
                "state='QUEUED' AND state_version=1 AND attempts=0 AND lease_epoch=0 "
                "AND lease_token IS NULL AND result_kind IS NULL AND result_hash IS NULL "
                "AND applied_at IS NULL AND charged_tokens=0 AND NOT usage_anomaly "
                "AND reserved_tokens=attempt_tokens*max_attempts"
            )
            op.execute(
                "CREATE POLICY planning_jobs_editor_create ON planning_jobs "
                f"FOR INSERT TO conceptflowai_app WITH CHECK({owner} AND {editor} AND {initial})"
            )
        else:
            op.execute(
                f"CREATE POLICY {table}_owner ON {table} FOR ALL TO conceptflowai_app "
                f"USING({owner}) WITH CHECK({owner})"
            )
    op.execute("GRANT USAGE ON SCHEMA public TO conceptflowai_planning_worker")
    op.execute(
        "GRANT INSERT ON TABLE planning_jobs,planning_payloads,planning_budget_windows "
        "TO conceptflowai_app"
    )
    op.execute("GRANT INSERT ON TABLE planning_attempts TO conceptflowai_planning_worker")
    op.execute(
        "GRANT UPDATE ON TABLE planning_budget_windows "
        "TO conceptflowai_app,conceptflowai_planning_worker"
    )
    op.execute(
        "GRANT UPDATE(state,state_version,reserved_tokens,charged_tokens,reserved_cost_microusd,"
        "charged_cost_microusd,usage_anomaly,lease_token,lease_expires_at,hard_deadline_at,finished_at,"
        "applied_at,applied_workflow_id,applied_draft_edit_token,error_code) "
        "ON TABLE planning_jobs TO conceptflowai_app"
    )
    op.execute(
        "GRANT UPDATE(state,state_version,attempts,available_at,reserved_tokens,charged_tokens,"
        "reserved_cost_microusd,charged_cost_microusd,usage_anomaly,result_kind,result_hash,error_code,"
        "lease_epoch,lease_token,lease_expires_at,hard_deadline_at,started_at,finished_at) "
        "ON TABLE planning_jobs TO conceptflowai_planning_worker"
    )
    op.execute(
        "GRANT UPDATE(state,settlement_state,usage,charged_tokens,charged_cost_microusd,"
        "cost_unknown,error_code,finished_at) ON TABLE planning_attempts TO conceptflowai_app"
    )
    op.execute(
        "GRANT UPDATE(state,settlement_state,usage,charged_tokens,charged_cost_microusd,"
        "cost_unknown,provider_request_id,error_code,dispatched_at,finished_at) "
        "ON TABLE planning_attempts TO conceptflowai_planning_worker"
    )
    op.execute(
        "GRANT UPDATE(result,checkpoint) ON TABLE planning_payloads "
        "TO conceptflowai_planning_worker"
    )
    op.execute("GRANT DELETE ON TABLE planning_payloads TO conceptflowai_planning_worker")
    op.execute("GRANT SELECT(id,active) ON TABLE users TO conceptflowai_planning_worker")
    op.execute(
        "GRANT SELECT(workspace_id,user_id,role) ON TABLE memberships "
        "TO conceptflowai_planning_worker"
    )
    op.execute(
        "CREATE POLICY memberships_planning_authorization ON memberships FOR SELECT "
        "TO conceptflowai_planning_worker USING(true)"
    )
    op.execute("""
        CREATE FUNCTION planning_snapshot_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN
        IF ROW(NEW.workspace_id,NEW.actor_user_id,NEW.budget_day,NEW.workflow_id,
            NEW.target_workflow_id,NEW.expected_draft_edit_token,NEW.parent_job_id,
            NEW.provider,NEW.model,NEW.policy_version,NEW.prompt_version,NEW.prompt_hash,
            NEW.schema_hash,NEW.catalog_hash,NEW.context_hash,NEW.input_hash,NEW.input_metadata,
            NEW.consent_scope,NEW.idempotency_key,NEW.request_hash,NEW.max_attempts,
            NEW.timeout_seconds,NEW.attempt_tokens,NEW.attempt_cost_microusd,
            NEW.created_at,NEW.expires_at,NEW.retain_until) IS DISTINCT FROM
            ROW(OLD.workspace_id,OLD.actor_user_id,OLD.budget_day,OLD.workflow_id,
            OLD.target_workflow_id,OLD.expected_draft_edit_token,OLD.parent_job_id,
            OLD.provider,OLD.model,OLD.policy_version,OLD.prompt_version,OLD.prompt_hash,
            OLD.schema_hash,OLD.catalog_hash,OLD.context_hash,OLD.input_hash,OLD.input_metadata,
            OLD.consent_scope,OLD.idempotency_key,OLD.request_hash,OLD.max_attempts,
            OLD.timeout_seconds,OLD.attempt_tokens,OLD.attempt_cost_microusd,
            OLD.created_at,OLD.expires_at,OLD.retain_until) THEN
            RAISE EXCEPTION 'Planning snapshots are immutable' USING ERRCODE='42501';
        END IF;
        IF NEW.state IS DISTINCT FROM OLD.state AND NOT (
            (OLD.state='QUEUED' AND NEW.state IN ('RUNNING','FAILED','CANCELLED')) OR
            (OLD.state='RUNNING' AND NEW.state IN ('QUEUED','SUCCEEDED','FAILED','CANCELLED')) OR
            (OLD.state='SUCCEEDED' AND NEW.state='FAILED' AND NEW.usage_anomaly
                AND OLD.applied_at IS NULL)
        ) THEN RAISE EXCEPTION 'Invalid planning transition' USING ERRCODE='23514'; END IF;
        IF NEW.state_version<OLD.state_version OR NEW.state_version>OLD.state_version+1 OR
            ((NEW.state IS DISTINCT FROM OLD.state
                OR NEW.applied_at IS DISTINCT FROM OLD.applied_at)
            AND NEW.state_version<>OLD.state_version+1) THEN
            RAISE EXCEPTION 'Invalid planning version' USING ERRCODE='23514';
        END IF;
        IF OLD.result_hash IS NOT NULL AND ROW(NEW.result_hash,NEW.result_kind)
            IS DISTINCT FROM ROW(OLD.result_hash,OLD.result_kind) THEN
            RAISE EXCEPTION 'Planning result identity is immutable' USING ERRCODE='42501';
        END IF;
        IF OLD.applied_at IS NOT NULL AND ROW(NEW.applied_at,NEW.applied_workflow_id,
            NEW.applied_draft_edit_token) IS DISTINCT FROM ROW(OLD.applied_at,
            OLD.applied_workflow_id,OLD.applied_draft_edit_token) THEN
            RAISE EXCEPTION 'Planning application is immutable' USING ERRCODE='42501';
        END IF;
        RETURN NEW;
        END $$
    """)
    op.execute("""
        CREATE FUNCTION planning_payload_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN
        IF current_user IN ('conceptflowai_app','conceptflowai_planning_worker') AND (
            ROW(NEW.workspace_id,NEW.job_id,NEW.input_payload,NEW.retain_until)
            IS DISTINCT FROM ROW(OLD.workspace_id,OLD.job_id,OLD.input_payload,OLD.retain_until)
            OR (OLD.result IS NOT NULL AND NEW.result IS DISTINCT FROM OLD.result)) THEN
            RAISE EXCEPTION 'Planning payload snapshots are immutable' USING ERRCODE='42501';
        END IF;
        RETURN NEW; END $$
    """)
    op.execute("REVOKE ALL ON FUNCTION planning_payload_guard() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER planning_payloads_snapshot_guard BEFORE UPDATE ON planning_payloads "
        "FOR EACH ROW EXECUTE FUNCTION planning_payload_guard()"
    )
    op.execute("REVOKE ALL ON FUNCTION planning_snapshot_guard() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER planning_jobs_snapshot_guard BEFORE UPDATE ON planning_jobs "
        "FOR EACH ROW EXECUTE FUNCTION planning_snapshot_guard()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER planning_payloads_snapshot_guard ON planning_payloads")
    op.execute("DROP FUNCTION planning_payload_guard()")
    op.execute("DROP TRIGGER planning_jobs_snapshot_guard ON planning_jobs")
    op.execute("DROP FUNCTION planning_snapshot_guard()")
    op.execute("DROP POLICY memberships_planning_authorization ON memberships")
    op.execute("REVOKE SELECT(id,active) ON TABLE users FROM conceptflowai_planning_worker")
    op.execute(
        "REVOKE SELECT(workspace_id,user_id,role) ON TABLE memberships "
        "FROM conceptflowai_planning_worker"
    )
    for table in (
        "planning_attempts",
        "planning_payloads",
        "planning_jobs",
        "planning_budget_windows",
    ):
        op.drop_table(table)
