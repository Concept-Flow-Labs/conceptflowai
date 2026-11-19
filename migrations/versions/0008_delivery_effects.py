"""Private approved post-run report links and fenced external-effect receipts.

Revision ID: 0008_delivery_effects
Revises: 0007_planning_jobs
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_delivery_effects"
down_revision: str | None = "0007_planning_jobs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_USER = "NULLIF(current_setting('app.user_id',true),'')::uuid"
CURRENT_WORKSPACE = "NULLIF(current_setting('app.workspace_id',true),'')::uuid"

DDL = (
    """
        CREATE TABLE delivery_recipient_bindings (
        id UUID NOT NULL,
        workspace_id UUID NOT NULL,
        actor_user_id UUID NOT NULL,
        address VARCHAR(320) NOT NULL,
        address_hash VARCHAR(64) NOT NULL,
        verification_source VARCHAR(100) NOT NULL,
        verified_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        revoked_at TIMESTAMP WITH TIME ZONE,
        PRIMARY KEY (id),
        CONSTRAINT uq_delivery_recipients_actor UNIQUE (workspace_id, actor_user_id, id),
        CONSTRAINT ck_delivery_recipients_hash CHECK (address_hash ~ '^[0-9a-f]{64}$'),
        FOREIGN KEY(workspace_id) REFERENCES workspaces (id) ON DELETE CASCADE,
        FOREIGN KEY(actor_user_id) REFERENCES users (id)
        )
    """,
    """
        CREATE TABLE delivery_standing_authorizations (
        id UUID NOT NULL,
        workspace_id UUID NOT NULL,
        actor_user_id UUID NOT NULL,
        workflow_id UUID NOT NULL,
        revision INTEGER NOT NULL,
        execution_hash VARCHAR(64) NOT NULL,
        recipient_binding_id UUID NOT NULL,
        sender_identity_hash VARCHAR(64) NOT NULL,
        sender VARCHAR(320) NOT NULL,
        provider VARCHAR(100) NOT NULL,
        template_version VARCHAR(100) NOT NULL,
        scope_hash VARCHAR(64) NOT NULL,
        daily_limit INTEGER NOT NULL,
        max_uses INTEGER NOT NULL,
        used_count INTEGER DEFAULT '0' NOT NULL,
        idempotency_key VARCHAR(128) NOT NULL,
        request_hash VARCHAR(64) NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
        revoked_at TIMESTAMP WITH TIME ZONE,
        state_version INTEGER DEFAULT '1' NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT uq_delivery_standing_actor UNIQUE (workspace_id, actor_user_id, id),
        CONSTRAINT uq_delivery_standing_command UNIQUE (workspace_id, actor_user_id,
        idempotency_key),
        CONSTRAINT fk_delivery_standing_revision FOREIGN KEY(workspace_id, workflow_id,
        revision) REFERENCES workflow_revisions (workspace_id, workflow_id, revision),
        CONSTRAINT fk_delivery_standing_recipient FOREIGN KEY(workspace_id, actor_user_id,
        recipient_binding_id) REFERENCES delivery_recipient_bindings (workspace_id,
        actor_user_id, id),
        CONSTRAINT ck_delivery_standing_bounds CHECK (daily_limit BETWEEN 1 AND 100 AND max_uses
        BETWEEN 1 AND 100 AND used_count BETWEEN 0 AND max_uses AND state_version>0),
        CONSTRAINT ck_delivery_standing_hashes CHECK (execution_hash ~ '^[0-9a-f]{64}$' AND
        sender_identity_hash ~ '^[0-9a-f]{64}$' AND scope_hash ~ '^[0-9a-f]{64}$' AND
        request_hash ~ '^[0-9a-f]{64}$'),
        CONSTRAINT ck_delivery_standing_expiry CHECK (expires_at>created_at AND
        expires_at<=created_at+interval '30 days'),
        FOREIGN KEY(workspace_id) REFERENCES workspaces (id) ON DELETE CASCADE,
        FOREIGN KEY(actor_user_id) REFERENCES users (id)
        )
    """,
    """
        CREATE TABLE delivery_quota_windows (
        workspace_id UUID NOT NULL,
        actor_user_id UUID NOT NULL,
        day DATE NOT NULL,
        policy_version VARCHAR(100) NOT NULL,
        daily_limit INTEGER NOT NULL,
        reserved INTEGER DEFAULT '0' NOT NULL,
        accepted INTEGER DEFAULT '0' NOT NULL,
        indeterminate INTEGER DEFAULT '0' NOT NULL,
        PRIMARY KEY (workspace_id, actor_user_id, day),
        CONSTRAINT ck_delivery_quota_bounds CHECK (daily_limit BETWEEN 1 AND 100 AND reserved>=0
        AND accepted>=0 AND indeterminate>=0 AND reserved+accepted+indeterminate<=daily_limit),
        FOREIGN KEY(workspace_id) REFERENCES workspaces (id) ON DELETE CASCADE,
        FOREIGN KEY(actor_user_id) REFERENCES users (id)
        )
    """,
    """
        CREATE TABLE delivery_workspace_quota_windows (
        workspace_id UUID NOT NULL,
        day DATE NOT NULL,
        policy_version VARCHAR(100) NOT NULL,
        daily_limit INTEGER NOT NULL,
        reserved INTEGER DEFAULT '0' NOT NULL,
        accepted INTEGER DEFAULT '0' NOT NULL,
        indeterminate INTEGER DEFAULT '0' NOT NULL,
        PRIMARY KEY (workspace_id, day),
        CONSTRAINT ck_delivery_workspace_quota_bounds CHECK (daily_limit BETWEEN 1 AND 1000 AND
        reserved>=0 AND accepted>=0 AND indeterminate>=0 AND
        reserved+accepted+indeterminate<=daily_limit),
        FOREIGN KEY(workspace_id) REFERENCES workspaces (id) ON DELETE CASCADE
        )
    """,
    """
        CREATE TABLE delivery_effects (
        id UUID NOT NULL,
        workspace_id UUID NOT NULL,
        actor_user_id UUID NOT NULL,
        run_id UUID NOT NULL,
        workflow_id UUID NOT NULL,
        revision INTEGER NOT NULL,
        execution_hash VARCHAR(64) NOT NULL,
        artifact_id UUID NOT NULL,
        artifact_sha256 VARCHAR(64) NOT NULL,
        artifact_version_id VARCHAR(1024) NOT NULL,
        artifact_expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
        recipient_binding_id UUID NOT NULL,
        provider VARCHAR(100) NOT NULL,
        sender VARCHAR(320) NOT NULL,
        sender_identity_hash VARCHAR(64) NOT NULL,
        template_version VARCHAR(100) NOT NULL,
        standing_authorization_id UUID,
        logical_action VARCHAR(100) NOT NULL,
        effect_key VARCHAR(64) NOT NULL,
        payload_hash VARCHAR(64) NOT NULL,
        payload JSONB NOT NULL,
        idempotency_key VARCHAR(128) NOT NULL,
        request_hash VARCHAR(64) NOT NULL,
        state VARCHAR(20) NOT NULL,
        state_version INTEGER DEFAULT '1' NOT NULL,
        attempts INTEGER DEFAULT '0' NOT NULL,
        max_attempts INTEGER NOT NULL,
        max_pending INTEGER NOT NULL,
        reconciliation_attempts INTEGER DEFAULT '0' NOT NULL,
        attempt_timeout_seconds INTEGER NOT NULL,
        quota_policy_version VARCHAR(100) NOT NULL,
        workspace_daily_limit INTEGER NOT NULL,
        daily_limit INTEGER NOT NULL,
        quota_day DATE,
        quota_reserved BOOLEAN DEFAULT false NOT NULL,
        reconcile_requested BOOLEAN DEFAULT false NOT NULL,
        cancel_requested BOOLEAN DEFAULT false NOT NULL,
        error_code VARCHAR(64),
        lease_epoch INTEGER DEFAULT '0' NOT NULL,
        lease_token UUID,
        lease_expires_at TIMESTAMP WITH TIME ZONE,
        hard_deadline_at TIMESTAMP WITH TIME ZONE,
        approval_expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
        finished_at TIMESTAMP WITH TIME ZONE,
        PRIMARY KEY (id),
        CONSTRAINT uq_delivery_effects_actor UNIQUE (workspace_id, actor_user_id, id),
        CONSTRAINT uq_delivery_effects_workspace UNIQUE (workspace_id, id),
        CONSTRAINT uq_delivery_effects_command UNIQUE (workspace_id, actor_user_id,
        idempotency_key),
        CONSTRAINT uq_delivery_effects_logical_key UNIQUE (effect_key),
        CONSTRAINT uq_delivery_effects_run_action UNIQUE (workspace_id, run_id, actor_user_id,
        logical_action),
        CONSTRAINT fk_delivery_effects_run FOREIGN KEY(workspace_id, run_id) REFERENCES runs
        (workspace_id, id) ON DELETE CASCADE,
        CONSTRAINT fk_delivery_effects_recipient FOREIGN KEY(workspace_id, actor_user_id,
        recipient_binding_id) REFERENCES delivery_recipient_bindings (workspace_id,
        actor_user_id, id),
        CONSTRAINT fk_delivery_effects_standing FOREIGN KEY(workspace_id, actor_user_id,
        standing_authorization_id) REFERENCES delivery_standing_authorizations (workspace_id,
        actor_user_id, id),
        CONSTRAINT ck_delivery_effects_state CHECK (state IN
        ('PREPARED','AWAITING_APPROVAL','READY','DISPATCHING','ACCEPTED','NOT_ACCEPTED','INDETERMINATE','CANCELLED')),
        CONSTRAINT ck_delivery_effects_counts CHECK (state_version>0 AND lease_epoch>=0 AND
        attempts BETWEEN 0 AND max_attempts AND max_attempts BETWEEN 1 AND 3 AND max_pending
        BETWEEN 1 AND 100 AND reconciliation_attempts BETWEEN 0 AND 10 AND
        attempt_timeout_seconds BETWEEN 1 AND 120),
        CONSTRAINT ck_delivery_effects_hashes CHECK (execution_hash ~ '^[0-9a-f]{64}$' AND
        artifact_sha256 ~ '^[0-9a-f]{64}$' AND sender_identity_hash ~ '^[0-9a-f]{64}$' AND
        payload_hash ~ '^[0-9a-f]{64}$' AND effect_key ~ '^[0-9a-f]{64}$' AND request_hash ~
        '^[0-9a-f]{64}$'),
        CONSTRAINT ck_delivery_effects_payload CHECK (jsonb_typeof(payload)='object' AND
        octet_length(payload::text)<=65536),
        CONSTRAINT ck_delivery_effects_expiry CHECK (expires_at>created_at AND
        expires_at<=artifact_expires_at AND approval_expires_at>created_at AND
        approval_expires_at<=expires_at),
        CONSTRAINT ck_delivery_effects_lease CHECK ((lease_token IS NULL AND lease_expires_at IS
        NULL AND hard_deadline_at IS NULL) OR (lease_token IS NOT NULL AND lease_expires_at IS
        NOT NULL AND hard_deadline_at IS NOT NULL AND state IN
        ('DISPATCHING','INDETERMINATE'))),
        CONSTRAINT ck_delivery_effects_quota CHECK (NOT quota_reserved OR quota_day IS NOT
        NULL),
        FOREIGN KEY(workspace_id) REFERENCES workspaces (id) ON DELETE CASCADE,
        FOREIGN KEY(actor_user_id) REFERENCES users (id)
        )
    """,
    """
        CREATE INDEX ix_delivery_effects_claim ON delivery_effects (state, created_at, id)
    """,
    """
        CREATE INDEX ix_delivery_effects_owner ON delivery_effects (workspace_id, actor_user_id,
        created_at, id)
    """,
    """
        CREATE TABLE delivery_approvals (
        id UUID NOT NULL,
        workspace_id UUID NOT NULL,
        effect_id UUID NOT NULL,
        payload_hash VARCHAR(64) NOT NULL,
        state VARCHAR(16) DEFAULT 'PENDING' NOT NULL,
        expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
        deciding_user_id UUID,
        decision_key VARCHAR(128),
        decision_hash VARCHAR(64),
        decided_at TIMESTAMP WITH TIME ZONE,
        PRIMARY KEY (id),
        CONSTRAINT fk_delivery_approvals_effect FOREIGN KEY(workspace_id, effect_id) REFERENCES
        delivery_effects (workspace_id, id) ON DELETE CASCADE,
        CONSTRAINT uq_delivery_approvals_effect UNIQUE (effect_id),
        CONSTRAINT ck_delivery_approvals_state CHECK (state IN
        ('PENDING','APPROVED','DENIED','EXPIRED','CANCELLED')),
        CONSTRAINT ck_delivery_approvals_hash CHECK (payload_hash ~ '^[0-9a-f]{64}$'),
        FOREIGN KEY(deciding_user_id) REFERENCES users (id)
        )
    """,
    """
        CREATE TABLE delivery_attempts (
        id UUID NOT NULL,
        workspace_id UUID NOT NULL,
        effect_id UUID NOT NULL,
        number INTEGER NOT NULL,
        kind VARCHAR(16) NOT NULL,
        lease_epoch INTEGER NOT NULL,
        lease_token UUID NOT NULL,
        worker_id VARCHAR(100) NOT NULL,
        state VARCHAR(20) DEFAULT 'RUNNING' NOT NULL,
        provider_message_id VARCHAR(255),
        provider_request_id VARCHAR(255),
        receipt JSONB,
        retry_key VARCHAR(128),
        retry_hash VARCHAR(64),
        started_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        dispatch_started_at TIMESTAMP WITH TIME ZONE,
        finished_at TIMESTAMP WITH TIME ZONE,
        PRIMARY KEY (id),
        CONSTRAINT fk_delivery_attempts_effect FOREIGN KEY(workspace_id, effect_id) REFERENCES
        delivery_effects (workspace_id, id) ON DELETE CASCADE,
        CONSTRAINT uq_delivery_attempts_number UNIQUE (effect_id, number),
        CONSTRAINT ck_delivery_attempts_kind CHECK (kind IN ('SEND','RECONCILE') AND number
        BETWEEN 1 AND 13 AND lease_epoch>0),
        CONSTRAINT ck_delivery_attempts_state CHECK (state IN
        ('RUNNING','ACCEPTED','NOT_ACCEPTED','INDETERMINATE','CANCELLED')),
        CONSTRAINT ck_delivery_attempts_receipt CHECK (receipt IS NULL OR
        (jsonb_typeof(receipt)='object' AND octet_length(receipt::text)<=4096))
        )
    """,
    """
        CREATE TABLE delivery_events (
        id UUID NOT NULL,
        workspace_id UUID NOT NULL,
        effect_id UUID NOT NULL,
        sequence INTEGER NOT NULL,
        event_type VARCHAR(64) NOT NULL,
        state VARCHAR(20) NOT NULL,
        error_code VARCHAR(64),
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT fk_delivery_events_effect FOREIGN KEY(workspace_id, effect_id) REFERENCES
        delivery_effects (workspace_id, id) ON DELETE CASCADE,
        CONSTRAINT uq_delivery_events_sequence UNIQUE (effect_id, sequence),
        CONSTRAINT ck_delivery_events_sequence CHECK (sequence>0)
        )
    """,
)


def upgrade() -> None:
    if not op.get_context().as_sql:
        for role in ("conceptflowai_delivery_worker", "conceptflowai_delivery_authorizer"):
            row = (
                op.get_bind()
                .execute(
                    sa.text(
                        "SELECT rolsuper,rolbypassrls,rolcreatedb,rolcreaterole "
                        "FROM pg_roles WHERE rolname=:role"
                    ),
                    {"role": role},
                )
                .first()
            )
            if row is None or any(row):
                raise RuntimeError("Provision restricted delivery database roles before migrating")
    for statement in DDL:
        op.execute(statement)
    tables = (
        "delivery_recipient_bindings",
        "delivery_standing_authorizations",
        "delivery_quota_windows",
        "delivery_workspace_quota_windows",
        "delivery_effects",
        "delivery_approvals",
        "delivery_attempts",
        "delivery_events",
    )
    for table in tables:
        op.execute(f"REVOKE ALL ON TABLE {table} FROM PUBLIC")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"GRANT SELECT ON TABLE {table} TO conceptflowai_app")
        if table not in {"delivery_recipient_bindings"}:
            op.execute(f"GRANT SELECT ON TABLE {table} TO conceptflowai_delivery_worker")
            op.execute(
                f"CREATE POLICY {table}_worker ON {table} FOR ALL "
                "TO conceptflowai_delivery_worker USING(true) WITH CHECK(true)"
            )
        if table in {"delivery_approvals", "delivery_attempts", "delivery_events"}:
            owner = (
                "EXISTS(SELECT 1 FROM delivery_effects "
                f"WHERE delivery_effects.id={table}.effect_id "
                f"AND delivery_effects.workspace_id={table}.workspace_id)"
            )
        else:
            owner = (
                f"({CURRENT_WORKSPACE} IS NULL OR workspace_id={CURRENT_WORKSPACE}) AND "
                "EXISTS(SELECT 1 FROM memberships JOIN users ON users.id=memberships.user_id "
                f"WHERE memberships.workspace_id={table}.workspace_id "
                f"AND memberships.user_id={CURRENT_USER} AND users.active)"
            )
            if table != "delivery_workspace_quota_windows":
                owner += f" AND actor_user_id={CURRENT_USER}"
        op.execute(
            f"CREATE POLICY {table}_owner ON {table} FOR ALL TO conceptflowai_app "
            f"USING({owner}) WITH CHECK({owner})"
        )
    op.execute(
        "GRANT USAGE ON SCHEMA public "
        "TO conceptflowai_delivery_worker,conceptflowai_delivery_authorizer"
    )
    op.execute(
        "GRANT INSERT ON TABLE delivery_recipient_bindings,delivery_standing_authorizations,"
        "delivery_effects,delivery_approvals,delivery_events,delivery_quota_windows,"
        "delivery_workspace_quota_windows TO conceptflowai_app"
    )
    op.execute("GRANT UPDATE(revoked_at) ON TABLE delivery_recipient_bindings TO conceptflowai_app")
    op.execute(
        "GRANT UPDATE(used_count,state_version,revoked_at) ON TABLE "
        "delivery_standing_authorizations TO conceptflowai_app"
    )
    op.execute(
        "GRANT UPDATE ON TABLE delivery_quota_windows,delivery_workspace_quota_windows "
        "TO conceptflowai_app,conceptflowai_delivery_worker"
    )
    op.execute(
        "GRANT INSERT ON TABLE delivery_quota_windows,delivery_workspace_quota_windows,"
        "delivery_attempts,delivery_events TO conceptflowai_delivery_worker"
    )
    shared_effect = (
        "state,state_version,quota_day,quota_reserved,reconcile_requested,"
        "cancel_requested,error_code,lease_token,lease_expires_at,hard_deadline_at,finished_at"
    )
    op.execute(f"GRANT UPDATE({shared_effect}) ON TABLE delivery_effects TO conceptflowai_app")
    op.execute(
        f"GRANT UPDATE({shared_effect},attempts,reconciliation_attempts,lease_epoch) "
        "ON TABLE delivery_effects TO conceptflowai_delivery_worker"
    )
    op.execute(
        "GRANT UPDATE(state,deciding_user_id,decision_key,decision_hash,decided_at) "
        "ON TABLE delivery_approvals TO conceptflowai_app"
    )
    op.execute(
        "GRANT UPDATE(state,decided_at) ON TABLE delivery_approvals "
        "TO conceptflowai_delivery_worker"
    )
    op.execute(
        "GRANT UPDATE(state,finished_at,retry_key,retry_hash) ON TABLE delivery_attempts "
        "TO conceptflowai_app"
    )
    op.execute(
        "GRANT UPDATE(state,receipt,provider_message_id,provider_request_id,"
        "dispatch_started_at,finished_at) ON TABLE delivery_attempts "
        "TO conceptflowai_delivery_worker"
    )
    # The NOLOGIN function owner has no general runtime connection or membership grant.
    # Its source access remains explicit and subject to forced RLS.
    for table in (
        "delivery_effects",
        "delivery_recipient_bindings",
        "delivery_standing_authorizations",
    ):
        op.execute(f"GRANT SELECT ON TABLE {table} TO conceptflowai_delivery_authorizer")
        op.execute(
            f"CREATE POLICY {table}_authorizer ON {table} FOR SELECT "
            "TO conceptflowai_delivery_authorizer USING(true)"
        )
    sources = {
        "users": "id,active,email,email_verified",
        "memberships": "workspace_id,user_id,role",
        "runs": "id,workspace_id,workflow_id,revision,initiator_user_id,"
        "state,execution_hash,outputs",
        "artifacts": "id,workspace_id,owner_user_id,state,origin,profile,media_type,"
        "generated_run_id,"
        "verified_sha256,object_version_id,expires_at",
    }
    for table, columns in sources.items():
        op.execute(f"GRANT SELECT({columns}) ON TABLE {table} TO conceptflowai_delivery_authorizer")
        if table != "users":
            op.execute(
                f"CREATE POLICY {table}_delivery_authorizer ON {table} FOR SELECT "
                "TO conceptflowai_delivery_authorizer USING(true)"
            )
    op.execute("""
        CREATE FUNCTION delivery_source_authorized(effect_uuid uuid) RETURNS boolean
        LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$
        SELECT EXISTS(
            SELECT 1 FROM public.delivery_effects e
            JOIN public.users u ON u.id=e.actor_user_id
            JOIN public.memberships m ON m.workspace_id=e.workspace_id AND m.user_id=u.id
            JOIN public.delivery_recipient_bindings b ON b.id=e.recipient_binding_id
                AND b.workspace_id=e.workspace_id AND b.actor_user_id=e.actor_user_id
            JOIN public.runs r ON r.id=e.run_id AND r.workspace_id=e.workspace_id
            JOIN public.artifacts a ON a.id=e.artifact_id AND a.workspace_id=e.workspace_id
            WHERE e.id=effect_uuid
                AND (session_user='conceptflowai_delivery_worker' OR
                    (session_user='conceptflowai_app' AND e.actor_user_id=
                        NULLIF(current_setting('app.user_id',true),'')::uuid AND
                        (NULLIF(current_setting('app.workspace_id',true),'')::uuid IS NULL OR
                         e.workspace_id=NULLIF(current_setting('app.workspace_id',true),'')::uuid)))
                AND u.active AND u.email_verified AND u.email IS NOT NULL
                AND length(u.email)-length(replace(u.email,'@',''))=1
                AND octet_length(u.email)=length(u.email)
                AND m.role IN ('owner','admin','builder','operator')
                AND b.revoked_at IS NULL AND b.address=
                    split_part(u.email,'@',1)||'@'||lower(split_part(u.email,'@',2))
                AND e.payload->>'recipient'=b.address AND e.payload->>'sender'=e.sender
                AND r.initiator_user_id=e.actor_user_id AND r.state='SUCCEEDED'
                AND r.workflow_id=e.workflow_id AND r.revision=e.revision
                AND r.execution_hash=e.execution_hash AND r.outputs->>'report'=a.id::text
                AND a.owner_user_id=e.actor_user_id AND a.generated_run_id=r.id
                AND a.state='READY' AND a.origin='GENERATED' AND a.profile='pdf-report-v1'
                AND a.media_type='application/pdf' AND a.verified_sha256=e.artifact_sha256
                AND a.object_version_id=e.artifact_version_id
                AND a.expires_at=e.artifact_expires_at AND a.expires_at>clock_timestamp()
                AND e.expires_at>clock_timestamp()
                AND (e.standing_authorization_id IS NULL OR EXISTS(
                    SELECT 1 FROM public.delivery_standing_authorizations s
                    WHERE s.id=e.standing_authorization_id AND s.workspace_id=e.workspace_id
                    AND s.actor_user_id=e.actor_user_id AND s.workflow_id=e.workflow_id
                    AND s.revision=e.revision AND s.execution_hash=e.execution_hash
                    AND s.recipient_binding_id=e.recipient_binding_id
                    AND s.sender_identity_hash=e.sender_identity_hash
                    AND s.sender=e.sender AND s.provider=e.provider
                    AND s.template_version=e.template_version AND s.revoked_at IS NULL
                    AND s.expires_at>clock_timestamp() AND m.role IN ('owner','admin','builder')
                ))
        ) $$
    """)
    op.execute("REVOKE ALL ON FUNCTION delivery_source_authorized(uuid) FROM PUBLIC")
    op.execute(
        "ALTER FUNCTION delivery_source_authorized(uuid) OWNER TO conceptflowai_delivery_authorizer"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION delivery_source_authorized(uuid) "
        "TO conceptflowai_app,conceptflowai_delivery_worker"
    )
    op.execute("""
        CREATE FUNCTION delivery_snapshot_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN
        IF TG_TABLE_NAME='delivery_effects' THEN
            IF ROW(NEW.workspace_id,NEW.actor_user_id,NEW.run_id,NEW.workflow_id,NEW.revision,
                NEW.execution_hash,NEW.artifact_id,NEW.artifact_sha256,NEW.artifact_version_id,
                NEW.artifact_expires_at,NEW.recipient_binding_id,NEW.provider,NEW.sender,
                NEW.sender_identity_hash,NEW.template_version,NEW.standing_authorization_id,
                NEW.logical_action,NEW.effect_key,NEW.payload_hash,NEW.payload,
                NEW.idempotency_key,NEW.request_hash,NEW.max_attempts,NEW.max_pending,
                NEW.attempt_timeout_seconds,NEW.quota_policy_version,NEW.daily_limit,
                NEW.workspace_daily_limit,NEW.approval_expires_at,NEW.created_at,NEW.expires_at)
                IS DISTINCT FROM
                ROW(OLD.workspace_id,OLD.actor_user_id,OLD.run_id,OLD.workflow_id,OLD.revision,
                OLD.execution_hash,OLD.artifact_id,OLD.artifact_sha256,OLD.artifact_version_id,
                OLD.artifact_expires_at,OLD.recipient_binding_id,OLD.provider,OLD.sender,
                OLD.sender_identity_hash,OLD.template_version,OLD.standing_authorization_id,
                OLD.logical_action,OLD.effect_key,OLD.payload_hash,OLD.payload,
                OLD.idempotency_key,OLD.request_hash,OLD.max_attempts,OLD.max_pending,
                OLD.attempt_timeout_seconds,OLD.quota_policy_version,OLD.daily_limit,
                OLD.workspace_daily_limit,OLD.approval_expires_at,OLD.created_at,OLD.expires_at)
            THEN RAISE EXCEPTION 'Delivery snapshots are immutable' USING ERRCODE='42501'; END IF;
            IF NEW.state IS DISTINCT FROM OLD.state AND NOT (
                (OLD.state='AWAITING_APPROVAL' AND NEW.state IN ('READY','CANCELLED')) OR
                (OLD.state='READY' AND NEW.state IN ('DISPATCHING','CANCELLED','NOT_ACCEPTED')) OR
                (OLD.state='DISPATCHING' AND NEW.state IN
                    ('READY','ACCEPTED','NOT_ACCEPTED','INDETERMINATE','CANCELLED')) OR
                (OLD.state='INDETERMINATE' AND NEW.state IN
                    ('ACCEPTED','NOT_ACCEPTED','CANCELLED')) OR
                (OLD.state='NOT_ACCEPTED' AND NEW.state='READY')
            ) THEN RAISE EXCEPTION 'Invalid delivery transition' USING ERRCODE='23514'; END IF;
            IF NEW.state_version<OLD.state_version OR NEW.state_version>OLD.state_version+1
                OR (NEW.state IS DISTINCT FROM OLD.state AND
                    NEW.state_version<>OLD.state_version+1) THEN
                RAISE EXCEPTION 'Invalid delivery version' USING ERRCODE='23514'; END IF;
        ELSIF TG_TABLE_NAME='delivery_recipient_bindings' THEN
            IF ROW(NEW.workspace_id,NEW.actor_user_id,NEW.address,NEW.address_hash,
                NEW.verification_source,NEW.verified_at) IS DISTINCT FROM
                ROW(OLD.workspace_id,OLD.actor_user_id,OLD.address,OLD.address_hash,
                OLD.verification_source,OLD.verified_at) OR
                (OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at) THEN
                RAISE EXCEPTION 'Recipient bindings are immutable' USING ERRCODE='42501'; END IF;
        ELSIF TG_TABLE_NAME='delivery_standing_authorizations' THEN
            IF ROW(NEW.workspace_id,NEW.actor_user_id,NEW.workflow_id,NEW.revision,
                NEW.execution_hash,NEW.recipient_binding_id,NEW.sender_identity_hash,
                NEW.sender,NEW.provider,NEW.template_version,NEW.scope_hash,NEW.daily_limit,
                NEW.max_uses,NEW.idempotency_key,NEW.request_hash,NEW.created_at,NEW.expires_at)
                IS DISTINCT FROM
                ROW(OLD.workspace_id,OLD.actor_user_id,OLD.workflow_id,OLD.revision,
                OLD.execution_hash,OLD.recipient_binding_id,OLD.sender_identity_hash,
                OLD.sender,OLD.provider,OLD.template_version,OLD.scope_hash,OLD.daily_limit,
                OLD.max_uses,OLD.idempotency_key,OLD.request_hash,OLD.created_at,OLD.expires_at)
                OR NEW.used_count<OLD.used_count OR NEW.state_version<>OLD.state_version+1
                OR (OLD.revoked_at IS NOT NULL
                    AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at) THEN
                RAISE EXCEPTION 'Standing scope is immutable' USING ERRCODE='42501'; END IF;
        ELSIF TG_TABLE_NAME='delivery_attempts' THEN
            IF ROW(NEW.workspace_id,NEW.effect_id,NEW.number,NEW.kind,NEW.lease_epoch,
                NEW.lease_token,NEW.worker_id,NEW.started_at) IS DISTINCT FROM
                ROW(OLD.workspace_id,OLD.effect_id,OLD.number,OLD.kind,OLD.lease_epoch,
                OLD.lease_token,OLD.worker_id,OLD.started_at) OR
                (OLD.dispatch_started_at IS NOT NULL AND NEW.dispatch_started_at
                    IS DISTINCT FROM OLD.dispatch_started_at) OR
                (OLD.retry_key IS NOT NULL AND ROW(NEW.retry_key,NEW.retry_hash)
                    IS DISTINCT FROM ROW(OLD.retry_key,OLD.retry_hash)) OR
                (OLD.state IN ('ACCEPTED','NOT_ACCEPTED','CANCELLED') AND
                    ROW(NEW.state,NEW.receipt,NEW.provider_message_id,NEW.provider_request_id,
                        NEW.finished_at) IS DISTINCT FROM
                    ROW(OLD.state,OLD.receipt,OLD.provider_message_id,OLD.provider_request_id,
                        OLD.finished_at)) THEN
                RAISE EXCEPTION 'Attempt evidence is immutable' USING ERRCODE='42501'; END IF;
        ELSIF TG_TABLE_NAME='delivery_approvals' THEN
            IF ROW(NEW.workspace_id,NEW.effect_id,NEW.payload_hash,NEW.expires_at)
                IS DISTINCT FROM ROW(OLD.workspace_id,OLD.effect_id,OLD.payload_hash,OLD.expires_at)
                OR (OLD.state<>'PENDING' AND NEW IS DISTINCT FROM OLD) THEN
                RAISE EXCEPTION 'Approval evidence is immutable' USING ERRCODE='42501'; END IF;
        END IF;
        RETURN NEW; END $$
    """)
    op.execute("REVOKE ALL ON FUNCTION delivery_snapshot_guard() FROM PUBLIC")
    for table in (
        "delivery_effects",
        "delivery_recipient_bindings",
        "delivery_standing_authorizations",
        "delivery_approvals",
        "delivery_attempts",
    ):
        op.execute(
            f"CREATE TRIGGER {table}_snapshot_guard BEFORE UPDATE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION delivery_snapshot_guard()"
        )


def downgrade() -> None:
    for table in (
        "delivery_effects",
        "delivery_recipient_bindings",
        "delivery_standing_authorizations",
        "delivery_approvals",
        "delivery_attempts",
    ):
        op.execute(f"DROP TRIGGER {table}_snapshot_guard ON {table}")
    op.execute("DROP FUNCTION delivery_snapshot_guard()")
    op.execute("DROP FUNCTION delivery_source_authorized(uuid)")
    sources = {
        "users": "id,active,email,email_verified",
        "memberships": "workspace_id,user_id,role",
        "runs": "id,workspace_id,workflow_id,revision,initiator_user_id,"
        "state,execution_hash,outputs",
        "artifacts": "id,workspace_id,owner_user_id,state,origin,profile,media_type,"
        "generated_run_id,"
        "verified_sha256,object_version_id,expires_at",
    }
    for table, columns in sources.items():
        if table != "users":
            op.execute(f"DROP POLICY {table}_delivery_authorizer ON {table}")
        op.execute(
            f"REVOKE SELECT({columns}) ON TABLE {table} FROM conceptflowai_delivery_authorizer"
        )
    for table in (
        "delivery_events",
        "delivery_attempts",
        "delivery_approvals",
        "delivery_effects",
        "delivery_workspace_quota_windows",
        "delivery_quota_windows",
        "delivery_standing_authorizations",
        "delivery_recipient_bindings",
    ):
        op.drop_table(table)
