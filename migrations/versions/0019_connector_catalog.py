"""Owned connector grants, approval-bound effects and broker-only encrypted vault.

Revision ID: 0019_connector_catalog
Revises: 0018_json_triggers
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0019_connector_catalog"
down_revision: str | None = "0018_json_triggers"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP = "conceptflowai_app"
RUNTIME = "conceptflowai_runtime_worker"
SCHEDULER = "conceptflowai_scheduler_worker"
BROKER = "conceptflowai_connector_worker"
HELPER = "conceptflowai_connector_authorizer"
ARCHIVER = "conceptflowai_operations_authorizer"
PURGER = "conceptflowai_purge_authorizer"
ACTOR = "NULLIF(current_setting('app.user_id',true),'')::uuid"
SCOPE = "NULLIF(current_setting('app.workspace_id',true),'')::uuid"
TABLES = (
    "connector_connections",
    "connector_effects",
    "connector_commands",
    "connector_quotas",
    "connector_credentials",
    "connector_oauth_states",
)
SNAPSHOTS = (
    ("operations_workspace_plan", "uuid"),
    ("operations_purge_plan", "uuid,uuid"),
    ("operations_purge_delete_content", "uuid,uuid"),
    ("operations_purge_complete", "uuid,uuid"),
    ("runtime_snapshot_guard", ""),
)


def _install(signature: str, body: str) -> None:
    op.execute(body)
    op.execute(f"ALTER FUNCTION {signature} OWNER TO {HELPER}")
    op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")


def upgrade() -> None:
    _roles()
    _tables()
    _permissions()
    _guards()
    _connection_functions()
    _effect_functions()
    _vault_functions()
    _purge()
    _timer_policy()
    _readiness(revision)


def _roles() -> None:
    op.execute(f"""
        DO $$ BEGIN
            IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='{BROKER}' AND
            rolcanlogin
                AND NOT (rolsuper OR rolbypassrls OR rolinherit OR rolcreatedb OR
                rolcreaterole
                OR rolreplication))
                OR NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='{HELPER}' AND
                NOT
                (rolcanlogin OR rolsuper OR rolbypassrls OR rolinherit OR
                rolcreatedb OR
                rolcreaterole OR rolreplication))
                OR EXISTS(SELECT 1 FROM pg_auth_members a JOIN pg_roles r ON
                r.oid=a.member OR
                r.oid=a.roleid
                    WHERE r.rolname IN ('{BROKER}','{HELPER}')) THEN
                RAISE EXCEPTION
                'Connector catalog requires precreated restricted broker roles';
            END IF;
        END $$
    """)


def _tables() -> None:
    op.execute("ALTER TABLE runs ADD COLUMN connector_snapshots jsonb NOT NULL DEFAULT '[]'::jsonb")
    op.execute(
        """
        ALTER TABLE runs ADD CONSTRAINT ck_runs_connectors
        CHECK(jsonb_typeof(connector_snapshots)='array' AND
        jsonb_array_length(connector_snapshots)<=100)
    """
    )
    op.execute("ALTER TABLE run_steps DROP CONSTRAINT ck_run_steps_state")
    op.execute(
        """
        ALTER TABLE run_steps ADD CONSTRAINT ck_run_steps_state CHECK(state IN
        ('PENDING','READY','RUNNING','RETRY_WAIT','WAITING_APPROVAL','SUCCEEDED',
        'FAILED','CANCELLED'))
    """
    )
    op.execute("""
        CREATE TABLE connector_connections (
            id UUID NOT NULL,
            workspace_id UUID NOT NULL,
            owner_user_id UUID NOT NULL,
            name VARCHAR(100) NOT NULL,
            provider VARCHAR(32) NOT NULL,
            policy_id VARCHAR(64) NOT NULL,
            policy_hash VARCHAR(64) NOT NULL,
            permissions JSONB NOT NULL,
            scope_hash VARCHAR(64) NOT NULL,
            credential_source VARCHAR(16) NOT NULL,
            credential_version INTEGER NOT NULL,
            subject_hash VARCHAR(64),
            state VARCHAR(16) NOT NULL,
            state_version INTEGER NOT NULL,
            revocation_generation INTEGER NOT NULL,
            daily_request_limit INTEGER NOT NULL,
            max_requests INTEGER NOT NULL,
            grant_max_days INTEGER NOT NULL,
            expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
            authorized_at TIMESTAMP WITH TIME ZONE,
            error_code VARCHAR(64),
            idempotency_key VARCHAR(128) NOT NULL,
            request_hash VARCHAR(64) NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            CONSTRAINT uq_connector_owner UNIQUE (workspace_id, owner_user_id, id),
            CONSTRAINT uq_connector_create UNIQUE (workspace_id, owner_user_id,
            idempotency_key),
            CONSTRAINT ck_connector_state CHECK (state IN
            ('DRAFT','ACTIVE','PAUSED','REVOKED','NEEDS_AUTH') AND state_version>0
            AND
            revocation_generation>0 AND credential_version>0),
            CONSTRAINT ck_connector_hashes CHECK (policy_hash ~ '^[0-9a-f]{64}$' AND
            scope_hash ~
            '^[0-9a-f]{64}$' AND request_hash ~ '^[0-9a-f]{64}$' AND policy_id ~
            '^[a-z][a-z0-9_-]{0,63}$'),
            CONSTRAINT ck_connector_permissions CHECK
            (jsonb_typeof(permissions)='object' AND
            octet_length(permissions::text)<=65536 AND char_length(name) BETWEEN 1
            AND 100 AND
            credential_source IN ('operator','oauth') AND (subject_hash IS NULL OR
            subject_hash ~
            '^[0-9a-f]{64}$')),
            CONSTRAINT ck_connector_limits CHECK (grant_max_days BETWEEN 1 AND 90
            AND daily_request_limit
            BETWEEN 1 AND 10000 AND max_requests BETWEEN 1 AND 3 AND
            expires_at>created_at AND
            expires_at<=created_at+grant_max_days*interval '24 hours' AND
            (state<>'ACTIVE' OR authorized_at
            IS NOT NULL)),
            FOREIGN KEY(workspace_id) REFERENCES workspaces (id) ON DELETE CASCADE,
            FOREIGN KEY(owner_user_id) REFERENCES users (id)
        )
    """)
    op.execute(
        """
        CREATE INDEX ix_connector_owner_list ON connector_connections (workspace_id,
        owner_user_id, created_at, id)
    """
    )
    op.execute("""
        CREATE TABLE connector_effects (
            id UUID NOT NULL,
            workspace_id UUID NOT NULL,
            owner_user_id UUID NOT NULL,
            connection_id UUID NOT NULL,
            run_id UUID NOT NULL,
            step_id UUID NOT NULL,
            node_id VARCHAR(100) NOT NULL,
            operation_id VARCHAR(128) NOT NULL,
            operation_version INTEGER NOT NULL,
            effect_kind VARCHAR(8) NOT NULL,
            arguments JSONB NOT NULL,
            output_schema JSONB NOT NULL,
            result_pointer VARCHAR(4096) NOT NULL,
            connection_version INTEGER NOT NULL,
            grant_generation INTEGER NOT NULL,
            scope_hash VARCHAR(64) NOT NULL,
            policy_hash VARCHAR(64) NOT NULL,
            catalog_hash VARCHAR(64) NOT NULL,
            broker_digest VARCHAR(64) NOT NULL,
            request_hash VARCHAR(64) NOT NULL,
            state VARCHAR(20) NOT NULL,
            state_version INTEGER NOT NULL,
            approved_at TIMESTAMP WITH TIME ZONE,
            expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
            attempt_id UUID,
            dispatch_token UUID,
            dispatched_at TIMESTAMP WITH TIME ZONE,
            result JSONB,
            error_code VARCHAR(64),
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            finished_at TIMESTAMP WITH TIME ZONE,
            PRIMARY KEY (id),
            CONSTRAINT uq_connector_effect_step UNIQUE (step_id),
            CONSTRAINT fk_connector_effect_connection FOREIGN KEY(workspace_id,
            owner_user_id,
            connection_id) REFERENCES connector_connections (workspace_id,
            owner_user_id, id),
            CONSTRAINT fk_connector_effect_step FOREIGN KEY(workspace_id, run_id,
            step_id) REFERENCES
            run_steps (workspace_id, run_id, id) ON DELETE CASCADE,
            CONSTRAINT ck_connector_effect_state CHECK (state IN
            ('WAITING_APPROVAL','APPROVED','DISPATCHED','SUCCEEDED','FAILED',
            'UNKNOWN','DENIED',
            'CANCELLED','EXPIRED') AND state_version>0 AND connection_version>0 AND
            grant_generation>0
            AND operation_version=1 AND effect_kind IN ('read','write')),
            CONSTRAINT ck_connector_effect_payload CHECK (request_hash ~
            '^[0-9a-f]{64}$' AND scope_hash ~
            '^[0-9a-f]{64}$' AND policy_hash ~ '^[0-9a-f]{64}$' AND catalog_hash ~
            '^[0-9a-f]{64}$' AND
            broker_digest ~ '^[0-9a-f]{64}$' AND jsonb_typeof(arguments)='object'
            AND
            octet_length(arguments::text)<=262144 AND
            jsonb_typeof(output_schema)='object' AND
            octet_length(output_schema::text)<=65536 AND (result IS NULL OR
            octet_length(result::text)<=262144)),
            CONSTRAINT ck_connector_effect_authority CHECK (expires_at>created_at
            AND (state NOT IN
            ('DISPATCHED','SUCCEEDED','UNKNOWN') OR (dispatch_token IS NOT NULL AND
            dispatched_at IS NOT
            NULL)) AND (state<>'APPROVED' OR approved_at IS NOT NULL))
        )
    """)
    op.execute(
        """
        CREATE INDEX ix_connector_effect_owner ON connector_effects (workspace_id,
        owner_user_id, state, id)
    """
    )
    op.execute("""
        CREATE TABLE connector_commands (
            id UUID NOT NULL,
            workspace_id UUID NOT NULL,
            owner_user_id UUID NOT NULL,
            target_id UUID NOT NULL,
            action VARCHAR(24) NOT NULL,
            idempotency_key VARCHAR(128) NOT NULL,
            request_hash VARCHAR(64) NOT NULL,
            result JSONB NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            CONSTRAINT uq_connector_command UNIQUE (workspace_id, owner_user_id, idempotency_key),
            CONSTRAINT ck_connector_command_result CHECK (request_hash ~ '^[0-9a-f]{64}$' AND
            jsonb_typeof(result)='object' AND octet_length(result::text)<=16384),
            FOREIGN KEY(workspace_id) REFERENCES workspaces (id) ON DELETE CASCADE,
            FOREIGN KEY(owner_user_id) REFERENCES users (id)
        )
    """)
    op.execute("""
        CREATE TABLE connector_quotas (
            connection_id UUID NOT NULL,
            day DATE NOT NULL,
            workspace_id UUID NOT NULL,
            requests INTEGER NOT NULL,
            PRIMARY KEY (connection_id, day),
            CONSTRAINT ck_connector_quota CHECK (requests BETWEEN 0 AND 10000),
            FOREIGN KEY(connection_id) REFERENCES connector_connections (id) ON DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE TABLE connector_credentials (
            connection_id UUID NOT NULL,
            workspace_id UUID NOT NULL,
            owner_user_id UUID NOT NULL,
            provider VARCHAR(32) NOT NULL,
            ciphertext BYTEA NOT NULL,
            nonce BYTEA NOT NULL,
            key_id VARCHAR(64) NOT NULL,
            version INTEGER NOT NULL,
            expires_at TIMESTAMP WITH TIME ZONE,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (connection_id),
            CONSTRAINT ck_connector_credential_ciphertext CHECK
            (octet_length(ciphertext) BETWEEN 16 AND
            65536 AND octet_length(nonce)=12 AND key_id ~ '^[A-Za-z0-9._-]{1,64}$'
            AND version>0),
            FOREIGN KEY(connection_id) REFERENCES connector_connections (id) ON
            DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE TABLE connector_oauth_states (
            state_hash VARCHAR(64) NOT NULL,
            session_hash VARCHAR(64) NOT NULL,
            connection_id UUID NOT NULL,
            workspace_id UUID NOT NULL,
            owner_user_id UUID NOT NULL,
            provider VARCHAR(32) NOT NULL,
            ciphertext BYTEA NOT NULL,
            nonce BYTEA NOT NULL,
            key_id VARCHAR(64) NOT NULL,
            expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
            consumed_at TIMESTAMP WITH TIME ZONE,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (state_hash),
            CONSTRAINT ck_connector_oauth_state CHECK (state_hash ~ '^[0-9a-f]{64}$' AND
            octet_length(ciphertext) BETWEEN 16 AND 65536 AND octet_length(nonce)=12 AND key_id ~
            '^[A-Za-z0-9._-]{1,64}$' AND expires_at>created_at AND expires_at<=created_at+interval
            '10 minutes'),
            FOREIGN KEY(session_hash) REFERENCES auth_sessions (token_hash) ON DELETE CASCADE,
            FOREIGN KEY(connection_id) REFERENCES connector_connections (id) ON DELETE CASCADE
        )
    """)
    op.execute("CREATE INDEX ix_connector_oauth_expiry ON connector_oauth_states (expires_at)")


def _owner(table: str, *, edit: bool = False) -> str:
    role = " AND m.role IN ('owner','admin','builder')" if edit else ""
    return (
        f"""
        {table}.owner_user_id={ACTOR} AND ({SCOPE} IS NULL OR
        {table}.workspace_id={SCOPE})
    """
        "AND EXISTS(SELECT 1 FROM public.memberships m JOIN public.users u ON u.id=m.user_id "
        "JOIN public.workspaces w ON w.id=m.workspace_id "
        f"WHERE m.workspace_id={table}.workspace_id AND m.user_id={ACTOR} "
        f"AND u.active AND w.lifecycle_state='ACTIVE'{role})"
    )


def _permissions() -> None:
    op.execute(f"GRANT EXECUTE ON FUNCTION workspace_active(uuid) TO {HELPER}")
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON {table} FROM PUBLIC")
        op.execute(f"GRANT SELECT,INSERT,UPDATE,DELETE ON {table} TO {HELPER}")
        op.execute(
            f"""
        CREATE POLICY {table}_authority ON {table} FOR ALL TO {HELPER} USING(true)
        WITH CHECK(true)
    """
        )
    for table in ("connector_connections", "connector_effects", "connector_commands"):
        op.execute(f"GRANT SELECT ON {table} TO {APP}")
        op.execute(
            f"""
        CREATE POLICY {table}_owner_read ON {table} FOR SELECT TO {APP}
        USING({_owner(table)})
    """
        )
    op.execute(f"GRANT INSERT ON connector_connections TO {APP}")
    op.execute(
        f"""
        CREATE POLICY connector_connections_owner_create ON connector_connections
        FOR INSERT TO
        {APP} WITH CHECK({_owner("connector_connections", edit=True)} AND
        state='DRAFT' AND
        state_version=1 AND revocation_generation=1 AND authorized_at IS NULL)
    """
    )
    op.execute(f"GRANT SELECT ON connector_connections TO {RUNTIME}")
    op.execute(f"""
        CREATE POLICY connector_connections_runtime_read ON connector_connections
        FOR SELECT TO
        {RUNTIME}
        USING(EXISTS(SELECT 1 FROM public.runs r WHERE
        r.workspace_id=connector_connections.workspace_id
            AND r.initiator_user_id=connector_connections.owner_user_id
            AND r.state IN ('QUEUED','RUNNING','CANCEL_REQUESTED') AND EXISTS(
                SELECT 1 FROM jsonb_array_elements(r.connector_snapshots) s
                WHERE s->>'connection_id'=connector_connections.id::text)))
    """)
    op.execute(f"GRANT SELECT ON connector_connections TO {SCHEDULER}")
    op.execute(f"""
        CREATE POLICY connector_connections_timer_read ON connector_connections FOR
        SELECT TO
        {SCHEDULER}
        USING(state='ACTIVE' AND EXISTS(SELECT 1 FROM public.json_triggers t
            JOIN public.workflow_revisions v ON v.workspace_id=t.workspace_id
                AND v.workflow_id=t.workflow_id AND v.revision=t.revision
            WHERE t.kind='timer' AND t.state='ACTIVE' AND
            t.workspace_id=connector_connections.workspace_id
                AND t.owner_user_id=connector_connections.owner_user_id
                AND EXISTS(SELECT 1 FROM
                jsonb_each_text(v.definition->'connection_bindings') b
                    WHERE b.value=connector_connections.id::text)))
    """)
    op.execute(f"GRANT SELECT,INSERT ON connector_effects TO {RUNTIME}")
    op.execute(
        f"""
        CREATE POLICY connector_effects_runtime_read ON connector_effects FOR SELECT
        TO
        {RUNTIME} USING(true)
    """
    )
    op.execute(
        f"""
        CREATE POLICY connector_effects_runtime_stage ON connector_effects FOR
        INSERT TO
        {RUNTIME} WITH CHECK(true)
    """
    )
    # NOLOGIN authorization owner alone may inspect a definition. The broker
    # gets EXECUTE capabilities, never SELECT on runs, source, sessions or tokens.
    for table, columns in (
        ("users", "id,active"),
        ("memberships", "workspace_id,user_id,role"),
        ("workspaces", "id,lifecycle_state"),
        ("auth_sessions", "token_hash,user_id,expires_at"),
        (
            "runs",
            """
        id,workspace_id,workflow_id,revision,initiator_user_id,definition,inputs,
                pinned_dependencies,connector_snapshots,definition_hash,
                execution_hash,state,expires_at
    """,
        ),
        (
            "run_steps",
            """
        id,workspace_id,run_id,node_id,ordinal,state,attempts,wake_version,available_at,
                lease_token,lease_expires_at,hard_deadline_at,output
    """,
        ),
        ("step_attempts", "id,workspace_id,run_id,step_id,state,lease_token"),
        (
            "workflow_revisions",
            "workspace_id,workflow_id,revision,definition,definition_hash,execution_hash,pinned_dependencies",
        ),
        ("run_events", "run_id,sequence"),
    ):
        op.execute(f"GRANT SELECT({columns}) ON {table} TO {HELPER}")
        op.execute(
            f"""
        CREATE POLICY {table}_connector_projection ON {table} FOR SELECT TO {HELPER}
        USING(true)
    """
        )
    op.execute(f"GRANT UPDATE(state) ON runs TO {HELPER}")
    op.execute(
        f"""
        CREATE POLICY runs_connector_lock ON runs FOR UPDATE TO {HELPER} USING(true)
        WITH CHECK(true)
    """
    )
    op.execute(f"GRANT UPDATE(state,wake_version,available_at) ON run_steps TO {HELPER}")
    op.execute(
        f"""
        CREATE POLICY run_steps_connector_approval ON run_steps FOR UPDATE TO
        {HELPER}
        USING(true) WITH CHECK(true)
    """
    )
    for table in ("runtime_outbox", "run_events"):
        op.execute(f"GRANT INSERT ON {table} TO {HELPER}")
        op.execute(
            f"""
        CREATE POLICY {table}_connector_wake ON {table} FOR INSERT TO {HELPER} WITH
        CHECK(true)
    """
        )


def _guards() -> None:
    _install(
        "connector_run_snapshot_guard()",
        """
        CREATE FUNCTION connector_run_snapshot_guard() RETURNS trigger LANGUAGE plpgsql
        SET search_path=pg_catalog AS $$ BEGIN
            IF NEW.connector_snapshots IS DISTINCT FROM OLD.connector_snapshots THEN
                RAISE EXCEPTION 'CONNECTOR_IMMUTABLE' USING ERRCODE='42501'; END IF;
            RETURN NEW;
        END $$
    """,
    )
    op.execute(
        "CREATE TRIGGER connector_run_snapshot_guard BEFORE UPDATE ON runs "
        "FOR EACH ROW EXECUTE FUNCTION connector_run_snapshot_guard()"
    )
    _install(
        "connector_snapshot_guard()",
        """
        CREATE FUNCTION connector_snapshot_guard() RETURNS trigger LANGUAGE plpgsql
        SECURITY DEFINER SET search_path=pg_catalog AS $$ BEGIN
            IF TG_TABLE_NAME='connector_connections' THEN
                IF TG_OP='UPDATE' AND (to_jsonb(NEW)-ARRAY['state','state_version',
                    'revocation_generation','authorized_at','error_code',
                    'updated_at']) IS
                    DISTINCT FROM
                    (to_jsonb(OLD)-ARRAY['state','state_version',
                    'revocation_generation',
                    'authorized_at','error_code','updated_at']) THEN
                    RAISE EXCEPTION 'CONNECTOR_IMMUTABLE' USING ERRCODE='42501'; END
                    IF;
                IF TG_OP='UPDATE' AND (NEW.state_version<>OLD.state_version+1 OR
                    NEW.revocation_generation<>OLD.revocation_generation+1 OR
                    OLD.state='REVOKED') THEN
                    RAISE EXCEPTION 'CONNECTOR_TRANSITION_INVALID' USING
                    ERRCODE='42501'; END
                    IF;
                IF NEW.state='ACTIVE' AND (NEW.expires_at<=clock_timestamp() OR
                    (NEW.credential_source='oauth' AND NOT EXISTS(SELECT 1 FROM
                    public.connector_credentials
                    WHERE connection_id=NEW.id))) THEN
                    RAISE EXCEPTION 'CONNECTOR_CREDENTIAL_REQUIRED' USING
                    ERRCODE='42501'; END
                    IF;
            ELSIF TG_TABLE_NAME='connector_effects' AND TG_OP='UPDATE' THEN
                IF (to_jsonb(NEW)-ARRAY['state','state_version','approved_at',
                'attempt_id',
                    'dispatch_token','dispatched_at','result','error_code',
                    'updated_at','finished_at'])
                    IS DISTINCT FROM (to_jsonb(OLD)-ARRAY['state','state_version',
                    'approved_at',
                    'attempt_id','dispatch_token','dispatched_at','result',
                    'error_code','updated_at',
                    'finished_at']) OR NEW.state_version<>OLD.state_version+1 THEN
                    RAISE EXCEPTION 'CONNECTOR_IMMUTABLE' USING ERRCODE='42501'; END
                    IF;
            END IF;
            RETURN NEW;
        END $$
    """,
    )
    for table in ("connector_connections", "connector_effects"):
        op.execute(
            f"""
        CREATE TRIGGER connector_snapshot_guard BEFORE INSERT OR UPDATE ON {table}
        FOR EACH ROW
        EXECUTE FUNCTION connector_snapshot_guard()
    """
        )
    _install(
        "connector_effect_stage_guard()",
        """
        CREATE FUNCTION connector_effect_stage_guard() RETURNS trigger LANGUAGE
        plpgsql
        SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE r record; s record; c record; n jsonb; binding jsonb; BEGIN
            SELECT
            id,workspace_id,workflow_id,revision,initiator_user_id,definition,inputs,
                pinned_dependencies,connector_snapshots,definition_hash,
                execution_hash,state,expires_at INTO r FROM public.runs WHERE
                id=NEW.run_id;
            SELECT
            id,workspace_id,run_id,node_id,ordinal,state,attempts,wake_version,
            available_at,
                lease_token,lease_expires_at,hard_deadline_at,output INTO s FROM
                public.run_steps WHERE id=NEW.step_id;
            SELECT * INTO c FROM public.connector_connections WHERE
            id=NEW.connection_id;
            SELECT value INTO n FROM jsonb_array_elements(r.definition->'nodes')
            WHERE
            value->>'id'=s.node_id;
            SELECT value INTO binding FROM
            jsonb_array_elements(r.connector_snapshots)
                WHERE value->>'alias'=n->'config'->>'connection_alias';
            IF r.id IS NULL OR s.id IS NULL OR c.id IS NULL OR s.run_id<>r.id
                OR s.workspace_id<>r.workspace_id OR
                NEW.workspace_id<>r.workspace_id
                OR NEW.owner_user_id<>r.initiator_user_id OR
                c.owner_user_id<>r.initiator_user_id
                OR c.workspace_id<>r.workspace_id OR
                n->>'type' IS DISTINCT FROM 'connector.operation'
                OR n->>'type_version' IS DISTINCT FROM '1.0.0' OR n->>'id' IS
                DISTINCT FROM NEW.node_id
                OR n->'config'->>'operation_id' IS DISTINCT FROM NEW.operation_id
                OR n->'config'->'output_schema' IS DISTINCT FROM NEW.output_schema
                OR n->'config'->>'result_pointer' IS DISTINCT FROM
                NEW.result_pointer
                OR binding IS NULL OR binding->>'connection_id' IS DISTINCT FROM
                c.id::text
                OR binding->>'scope_hash' IS DISTINCT FROM c.scope_hash OR
                binding->>'policy_hash' IS DISTINCT FROM c.policy_hash
                OR (binding->>'connection_version')::integer IS DISTINCT FROM
                c.state_version
                OR (binding->>'grant_generation')::integer IS DISTINCT FROM
                c.revocation_generation
                OR NEW.scope_hash<>c.scope_hash OR NEW.policy_hash<>c.policy_hash
                OR NEW.connection_version<>c.state_version OR
                NEW.grant_generation<>c.revocation_generation
                OR c.state<>'ACTIVE' OR c.expires_at<=clock_timestamp()
                OR r.state NOT IN ('QUEUED','RUNNING') OR
                r.expires_at<=clock_timestamp()
                OR s.state NOT IN ('READY','WAITING_APPROVAL') OR s.attempts<>0
                OR NEW.expires_at>LEAST(r.expires_at,c.expires_at,
                clock_timestamp()+interval
                '15 minutes')
                OR NOT (c.permissions->'allowed_operations' ? NEW.operation_id)
                OR (NEW.effect_kind='write' AND (NEW.state<>'WAITING_APPROVAL' OR
                NEW.approved_at IS NOT NULL))
                OR (NEW.effect_kind='read' AND NEW.state<>'APPROVED') THEN
                RAISE EXCEPTION 'CONNECTOR_EFFECT_SCOPE' USING ERRCODE='42501'; END
                IF;
            RETURN NEW;
        END $$
    """,
    )
    op.execute(
        """
        CREATE TRIGGER connector_effect_stage_guard BEFORE INSERT ON connector_effects FOR EACH
        ROW EXECUTE FUNCTION connector_effect_stage_guard()
    """
    )


def _connection_functions() -> None:
    _install(
        "connector_member(uuid,uuid)",
        """
        CREATE FUNCTION connector_member(owner uuid,workspace uuid) RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
            SELECT EXISTS(SELECT 1 FROM public.memberships m JOIN public.users u ON u.id=m.user_id
                JOIN public.workspaces w ON w.id=m.workspace_id WHERE m.user_id=owner
                AND m.workspace_id=workspace AND u.active AND w.lifecycle_state='ACTIVE'
                AND m.role IN ('owner','admin','builder'))
        $$
    """,
    )
    _install(
        "connector_transition(uuid,text,integer,text,text)",
        f"""
        CREATE FUNCTION connector_transition(identity uuid,action text,version
        integer,key
        text,scope text)
        RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS
        $$
        DECLARE c public.connector_connections%ROWTYPE; prior record; requested
        text; target
        text; BEGIN
            SELECT * INTO c FROM public.connector_connections WHERE id=identity FOR
            UPDATE;
            IF c.id IS NULL OR c.owner_user_id IS DISTINCT FROM {ACTOR} OR
                c.workspace_id IS DISTINCT FROM {SCOPE} OR NOT
                public.connector_member(c.owner_user_id,c.workspace_id) THEN
                RAISE EXCEPTION 'CONNECTOR_NOT_FOUND' USING ERRCODE='42501'; END IF;
            IF key!~'^[A-Za-z0-9._:-]{{1,128}}$' OR action NOT IN ('activate',
            'pause','revoke')
            THEN
                RAISE EXCEPTION 'CONNECTOR_COMMAND_INVALID' USING ERRCODE='22023';
                END IF;
            requested=encode(sha256(convert_to(jsonb_build_object('id',identity,
            'action',action,
                'version',version,'scope',scope)::text,'UTF8')),'hex');
            SELECT * INTO prior FROM public.connector_commands WHERE
            workspace_id=c.workspace_id
                AND owner_user_id=c.owner_user_id AND idempotency_key=key;
            IF FOUND THEN
                IF prior.request_hash<>requested THEN
                    RAISE EXCEPTION 'CONNECTOR_IDEMPOTENCY_CONFLICT' USING
                    ERRCODE='40001'; END
                    IF;
                RETURN;
            END IF;
            IF c.state_version<>version OR c.scope_hash<>scope OR c.state='REVOKED'
            THEN
                RAISE EXCEPTION 'CONNECTOR_VERSION_CONFLICT' USING ERRCODE='40001';
                END IF;
            target=CASE action WHEN 'activate' THEN 'ACTIVE' WHEN 'pause' THEN
            'PAUSED' ELSE
            'REVOKED' END;
            UPDATE public.connector_connections SET state=target,
            state_version=state_version+1,
                revocation_generation=revocation_generation+1,authorized_at=CASE
                WHEN
                target='ACTIVE'
                THEN clock_timestamp() ELSE NULL
                END,error_code=NULL,updated_at=clock_timestamp() WHERE id=identity;
            IF target='REVOKED' THEN
                DELETE FROM public.connector_credentials WHERE
                connection_id=identity;
                DELETE FROM public.connector_oauth_states WHERE
                connection_id=identity;
            END IF;
            INSERT INTO
            public.connector_commands(id,workspace_id,owner_user_id,target_id,action,
                idempotency_key,request_hash,result)
                VALUES(gen_random_uuid(),c.workspace_id,c.owner_user_id,
                identity,action,key,requested,jsonb_build_object('state',target,
                'state_version',version+1));
        END $$
    """,
    )
    op.execute(
        f"""
        GRANT EXECUTE ON FUNCTION connector_transition(uuid,text,integer,text,text)
        TO {APP}
    """
    )
    _install(
        "connector_broker_connection(uuid,uuid,uuid,text,boolean)",
        """
        CREATE FUNCTION connector_broker_connection(identity uuid,owner uuid,workspace
        uuid,session text,draft boolean)
        RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE c public.connector_connections%ROWTYPE; BEGIN
            SELECT * INTO c FROM public.connector_connections WHERE id=identity;
            IF c.id IS NULL OR NOT public.connector_member(c.owner_user_id,c.workspace_id)
                OR c.expires_at<=clock_timestamp() OR c.state='REVOKED'
                OR (NOT draft AND c.state<>'ACTIVE') OR
                (draft AND c.state NOT IN ('DRAFT','ACTIVE','PAUSED','NEEDS_AUTH')) OR
                (owner IS NOT NULL AND owner<>c.owner_user_id) OR
                (workspace IS NOT NULL AND workspace<>c.workspace_id) OR
                (session IS NOT NULL AND NOT EXISTS(SELECT 1 FROM public.auth_sessions a
                    WHERE a.token_hash=session AND a.user_id=c.owner_user_id AND
                    a.expires_at>clock_timestamp())) THEN
                RAISE EXCEPTION 'CONNECTOR_GRANT_UNAVAILABLE' USING ERRCODE='42501'; END IF;
            RETURN to_jsonb(c)-ARRAY['idempotency_key','request_hash'];
        END $$
    """,
    )
    op.execute(
        f"""
        GRANT EXECUTE ON FUNCTION connector_broker_connection(uuid,uuid,uuid,text,
        boolean) TO {BROKER}
    """
    )


def _effect_functions() -> None:
    _install(
        "connector_retire_effects(uuid,text,text,timestamp with time zone)",
        """
        CREATE FUNCTION connector_retire_effects(identity uuid,target text,error text,
            retired timestamp with time zone) RETURNS void LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog AS $$ DECLARE r record; s record; BEGIN
            SELECT state INTO r FROM public.runs WHERE id=identity FOR UPDATE;
            IF r.state IS NULL OR r.state<>target OR
                target NOT IN ('FAILED','CANCELLED','EXPIRED') THEN
                RAISE EXCEPTION 'CONNECTOR_RETIRE_INVALID' USING ERRCODE='42501'; END IF;
            FOR s IN SELECT id FROM public.run_steps WHERE run_id=identity
                ORDER BY ordinal FOR UPDATE LOOP
                UPDATE public.connector_effects SET state=CASE
                    WHEN state='DISPATCHED' THEN 'UNKNOWN'
                    WHEN target='EXPIRED' THEN 'EXPIRED' WHEN target='CANCELLED'
                    THEN 'CANCELLED' ELSE 'FAILED' END,
                    state_version=state_version+1,error_code=CASE WHEN state='DISPATCHED'
                    THEN 'CONNECTOR_OUTCOME_UNKNOWN' ELSE error END,
                    finished_at=retired,updated_at=retired
                    WHERE step_id=s.id AND state IN ('WAITING_APPROVAL','APPROVED','DISPATCHED');
            END LOOP;
        END $$
    """,
    )
    op.execute(
        f"GRANT EXECUTE ON FUNCTION "
        f"connector_retire_effects(uuid,text,text,timestamp with time zone) TO {RUNTIME}"
    )
    _install(
        "connector_pointer(jsonb,text)",
        """
        CREATE FUNCTION connector_pointer(value jsonb,pointer text) RETURNS jsonb
        LANGUAGE plpgsql IMMUTABLE SET search_path=pg_catalog AS $$
        DECLARE part text; current jsonb=value; BEGIN
            IF pointer='' THEN RETURN current; END IF;
            IF pointer IS NULL OR pointer!~'^/' THEN
                RAISE EXCEPTION 'CONNECTOR_BINDING_INVALID' USING ERRCODE='22023'; END IF;
            FOREACH part IN ARRAY string_to_array(substr(pointer,2),'/') LOOP
                part=replace(replace(part,'~1','/'),'~0','~');
                IF jsonb_typeof(current)<>'object' OR NOT current ? part THEN
                    RAISE EXCEPTION 'CONNECTOR_BINDING_INVALID' USING ERRCODE='22023'; END IF;
                current=current->part;
            END LOOP;
            RETURN current;
        END $$
    """,
    )
    _install(
        "connector_broker_context(uuid,uuid,uuid)",
        """
        CREATE FUNCTION connector_broker_context(identity uuid,attempt uuid,lease
        uuid)
        RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog
        AS $$
        DECLARE e public.connector_effects%ROWTYPE; r record; s record; c record; a
        record;
            n jsonb; pin jsonb; snapshot jsonb; b jsonb; bound jsonb; producer
            record; BEGIN
            SELECT * INTO e FROM public.connector_effects WHERE id=identity;
            IF e.id IS NULL THEN RAISE EXCEPTION 'CONNECTOR_NOT_FOUND' USING
            ERRCODE='42501';
            END IF;
            SELECT
            id,workspace_id,workflow_id,revision,initiator_user_id,definition,inputs,
                pinned_dependencies,connector_snapshots,definition_hash,
                execution_hash,state,expires_at INTO r FROM public.runs WHERE
                id=e.run_id FOR UPDATE;
            SELECT
            id,workspace_id,run_id,node_id,ordinal,state,attempts,wake_version,
            available_at,
                lease_token,lease_expires_at,hard_deadline_at,output INTO s FROM
                public.run_steps WHERE id=e.step_id FOR UPDATE;
            SELECT * INTO c FROM public.connector_connections WHERE
            id=e.connection_id FOR
            UPDATE;
            SELECT * INTO e FROM public.connector_effects WHERE id=identity FOR
            UPDATE;
            SELECT id,workspace_id,run_id,step_id,state,lease_token INTO a FROM
            public.step_attempts WHERE id=attempt;
            SELECT value INTO n FROM jsonb_array_elements(r.definition->'nodes')
            WHERE
            value->>'id'=e.node_id;
            SELECT value INTO pin FROM jsonb_array_elements(r.pinned_dependencies)
                WHERE value->>'type'='connector.operation' AND
                value->>'type_version'='1.0.0';
            SELECT value INTO snapshot FROM
            jsonb_array_elements(r.connector_snapshots)
                WHERE value->>'alias'=n->'config'->>'connection_alias';
            IF r.id IS NULL OR s.id IS NULL OR c.id IS NULL OR a.id IS NULL OR n IS
            NULL OR pin
            IS NULL OR snapshot IS NULL
                OR r.state<>'RUNNING' OR r.expires_at<=clock_timestamp()
                OR NOT EXISTS(SELECT 1 FROM public.workflow_revisions v WHERE
                    v.workspace_id=r.workspace_id
                    AND v.workflow_id=r.workflow_id AND v.revision=r.revision AND
                    v.definition=r.definition
                    AND v.definition_hash=r.definition_hash AND
                    v.execution_hash=r.execution_hash
                    AND v.pinned_dependencies=r.pinned_dependencies)
                OR s.state<>'RUNNING' OR s.lease_token IS DISTINCT FROM lease
                OR s.lease_expires_at<=clock_timestamp() OR
                s.hard_deadline_at<=clock_timestamp()
                OR a.run_id<>r.id OR a.step_id<>s.id OR
                a.workspace_id<>r.workspace_id
                OR a.state<>'RUNNING' OR a.lease_token IS DISTINCT FROM lease
                OR e.state<>'APPROVED' OR e.expires_at<=clock_timestamp()
                OR e.owner_user_id<>r.initiator_user_id OR
                e.workspace_id<>r.workspace_id
                OR c.owner_user_id<>r.initiator_user_id OR
                c.workspace_id<>r.workspace_id
                OR c.state<>'ACTIVE' OR c.expires_at<=clock_timestamp()
                OR NOT public.connector_member(c.owner_user_id,c.workspace_id)
                OR c.scope_hash<>e.scope_hash OR c.policy_hash<>e.policy_hash
                OR c.state_version<>e.connection_version OR
                c.revocation_generation<>e.grant_generation
                OR NOT (c.permissions->'allowed_operations' ? e.operation_id)
                OR snapshot->>'connection_id' IS DISTINCT FROM c.id::text OR
                snapshot->>'scope_hash' IS DISTINCT FROM c.scope_hash
                OR snapshot->>'policy_hash' IS DISTINCT FROM c.policy_hash
                OR (snapshot->>'connection_version')::integer IS DISTINCT FROM
                c.state_version
                OR (snapshot->>'grant_generation')::integer IS DISTINCT FROM
                c.revocation_generation
                OR
                r.definition->'connection_bindings'->>
                (n->'config'->>'connection_alias') IS DISTINCT FROM c.id::text
                OR n->>'type' IS DISTINCT FROM 'connector.operation' OR
                n->>'type_version' IS DISTINCT FROM '1.0.0'
                OR n->'config'->>'operation_id' IS DISTINCT FROM e.operation_id
                OR n->'config'->'output_schema' IS DISTINCT FROM e.output_schema OR
                n->'config'->>'result_pointer' IS DISTINCT FROM e.result_pointer
                OR pin->'asset_digests'->>'connector:broker' IS DISTINCT FROM
                e.broker_digest
                OR pin->'asset_digests'->>'connector:catalog' IS DISTINCT FROM
                e.catalog_hash THEN
                RAISE EXCEPTION 'CONNECTOR_AUTHORITY_LOST' USING ERRCODE='42501';
                END IF;
            b=n->'inputs'->'value';
            IF b->>'source'='literal' THEN bound=b->'value';
            ELSIF b->>'source'='input' THEN
            bound=public.connector_pointer(r.inputs,b->>'pointer');
            ELSIF b->>'source'='node' THEN
                SELECT id,output INTO producer FROM public.run_steps WHERE
                run_id=r.id
                    AND node_id=b->>'node_id' AND ordinal<s.ordinal AND
                    state='SUCCEEDED';
                IF producer.id IS NULL THEN RAISE EXCEPTION
                'CONNECTOR_BINDING_INVALID' USING
                ERRCODE='42501'; END IF;
                bound=public.connector_pointer(producer.output,b->>'pointer');
            ELSIF b=jsonb_build_object('source','system','key','run_id') THEN
            bound=to_jsonb(r.id::text);
            ELSE RAISE EXCEPTION 'CONNECTOR_BINDING_INVALID' USING ERRCODE='42501';
            END IF;
            IF bound IS DISTINCT FROM e.arguments OR jsonb_typeof(bound)<>'object'
            THEN
                RAISE EXCEPTION 'CONNECTOR_REQUEST_CHANGED' USING ERRCODE='42501';
                END IF;
            RETURN
            jsonb_build_object('effect',to_jsonb(e),'connection',
            to_jsonb(c)-ARRAY['request_hash','idempotency_key'],
                'node',n,'binding',b,'binding_value',bound,'input_schema',
                n->'config'->'input_schema',
                'run_id',r.id,'attempt_id',attempt,'lease_token',lease,
                'definition_hash',r.definition_hash,'execution_hash',
                r.execution_hash);
        END $$
    """,
    )
    op.execute(f"GRANT EXECUTE ON FUNCTION connector_broker_context(uuid,uuid,uuid) TO {BROKER}")
    _install(
        "connector_broker_dispatch(uuid,uuid,uuid,uuid)",
        """
        CREATE FUNCTION connector_broker_dispatch(identity uuid,attempt uuid,lease uuid,dispatch
        uuid)
        RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE context jsonb; c record; reserved integer; BEGIN
            IF dispatch IS NULL THEN RAISE EXCEPTION 'CONNECTOR_DISPATCH_INVALID' USING
            ERRCODE='22023'; END IF;
            context=public.connector_broker_context(identity,attempt,lease);
            SELECT * INTO c FROM public.connector_connections WHERE
            id=(context->'connection'->>'id')::uuid;
            INSERT INTO public.connector_quotas(connection_id,day,workspace_id,requests)
                VALUES(c.id,(clock_timestamp() AT TIME ZONE
                'UTC')::date,c.workspace_id,c.max_requests)
                ON CONFLICT(connection_id,day) DO UPDATE SET
                requests=connector_quotas.requests+EXCLUDED.requests
                WHERE connector_quotas.requests+EXCLUDED.requests<=c.daily_request_limit
                RETURNING requests INTO reserved;
            IF reserved IS NULL OR reserved>c.daily_request_limit THEN
                RAISE EXCEPTION 'CONNECTOR_DAILY_LIMIT' USING ERRCODE='54000'; END IF;
            UPDATE public.connector_effects SET
            state='DISPATCHED',state_version=state_version+1,
                attempt_id=attempt,dispatch_token=dispatch,dispatched_at=clock_timestamp(),
                updated_at=clock_timestamp() WHERE id=identity;
            RETURN jsonb_set(context,'{effect}',(SELECT to_jsonb(e) FROM
            public.connector_effects e WHERE id=identity));
        END $$
    """,
    )
    op.execute(
        f"""
        GRANT EXECUTE ON FUNCTION connector_broker_dispatch(uuid,uuid,uuid,uuid) TO
        {BROKER}
    """
    )
    _install(
        "connector_broker_settle(uuid,uuid,uuid,uuid,text,jsonb,text)",
        """
        CREATE FUNCTION connector_broker_settle(identity uuid,attempt uuid,lease
        uuid,dispatch
        uuid,
            target text,payload jsonb,error text) RETURNS jsonb LANGUAGE plpgsql
            SECURITY
            DEFINER
            SET search_path=pg_catalog AS $$
        DECLARE e public.connector_effects%ROWTYPE; a record; BEGIN
            SELECT * INTO e FROM public.connector_effects WHERE id=identity;
            IF e.id IS NULL THEN RAISE EXCEPTION 'CONNECTOR_NOT_FOUND' USING
            ERRCODE='42501';
            END IF;
            PERFORM 1 FROM public.runs WHERE id=e.run_id FOR UPDATE;
            PERFORM 1 FROM public.run_steps WHERE id=e.step_id FOR UPDATE;
            SELECT * INTO e FROM public.connector_effects WHERE id=identity FOR
            UPDATE;
            SELECT id,workspace_id,run_id,step_id,state,lease_token INTO a FROM
            public.step_attempts WHERE id=attempt;
            IF target NOT IN ('SUCCEEDED','FAILED','UNKNOWN') OR a.id IS NULL OR
            a.step_id<>e.step_id
                OR a.run_id<>e.run_id OR a.lease_token IS DISTINCT FROM lease
                OR e.attempt_id IS DISTINCT FROM attempt OR e.dispatch_token IS
                DISTINCT FROM
                dispatch
                OR (error IS NOT NULL AND error!~'^CONNECTOR_[A-Z0-9_]{1,53}$') THEN
                RAISE EXCEPTION 'CONNECTOR_SETTLEMENT_INVALID' USING
                ERRCODE='42501'; END IF;
            IF e.state<>'DISPATCHED' THEN
                IF e.state=target AND e.result IS NOT DISTINCT FROM payload AND
                e.error_code IS
                NOT DISTINCT FROM error THEN
                    RETURN to_jsonb(e); END IF;
                RAISE EXCEPTION 'CONNECTOR_NOT_REPLAYABLE' USING ERRCODE='42501';
                END IF;
            UPDATE public.connector_effects SET state=target,
            state_version=state_version+1,
                result=payload,error_code=error,finished_at=clock_timestamp(),
                updated_at=clock_timestamp()
                WHERE id=identity RETURNING * INTO e;
            RETURN to_jsonb(e);
        END $$
    """,
    )
    op.execute(
        f"""
        GRANT EXECUTE ON FUNCTION connector_broker_settle(uuid,uuid,uuid,uuid,text,
        jsonb,text)
        TO {BROKER}
    """
    )
    _install(
        "connector_decide(uuid,boolean,integer,text,text)",
        f"""
        CREATE FUNCTION connector_decide(identity uuid,approve boolean,version
        integer,hash
        text,key text)
        RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS
        $$
        DECLARE e public.connector_effects%ROWTYPE; r record; s record; c record;
        prior record;
        requested text; BEGIN
            SELECT * INTO e FROM public.connector_effects WHERE id=identity;
            IF e.id IS NULL OR e.owner_user_id IS DISTINCT FROM {ACTOR} OR
            e.workspace_id IS
            DISTINCT FROM {SCOPE}
                OR NOT public.connector_member(e.owner_user_id,e.workspace_id) THEN
                RAISE EXCEPTION 'CONNECTOR_NOT_FOUND' USING ERRCODE='42501'; END IF;
            SELECT
            id,workspace_id,workflow_id,revision,initiator_user_id,definition,inputs,
                pinned_dependencies,connector_snapshots,definition_hash,
                execution_hash,state,expires_at INTO r FROM public.runs WHERE
                id=e.run_id FOR UPDATE;
            SELECT
            id,workspace_id,run_id,node_id,ordinal,state,attempts,wake_version,
            available_at,
                lease_token,lease_expires_at,hard_deadline_at,output INTO s FROM
                public.run_steps WHERE id=e.step_id FOR UPDATE;
            SELECT * INTO c FROM public.connector_connections WHERE
            id=e.connection_id FOR
            UPDATE;
            SELECT * INTO e FROM public.connector_effects WHERE id=identity FOR
            UPDATE;
            requested=encode(sha256(convert_to(jsonb_build_object('id',identity,
            'approve',approve,
                'version',version,'hash',hash)::text,'UTF8')),'hex');
            SELECT * INTO prior FROM public.connector_commands WHERE
            workspace_id=e.workspace_id
                AND owner_user_id=e.owner_user_id AND idempotency_key=key;
            IF FOUND THEN
                IF prior.request_hash<>requested THEN RAISE EXCEPTION
                'CONNECTOR_IDEMPOTENCY_CONFLICT' USING ERRCODE='40001'; END IF;
                RETURN;
            END IF;
            IF key!~'^[A-Za-z0-9._:-]{{1,128}}$' OR e.state<>'WAITING_APPROVAL' OR
            e.state_version<>version
                OR e.request_hash<>hash OR e.expires_at<=clock_timestamp()
                OR r.state<>'RUNNING' OR r.expires_at<=clock_timestamp()
                OR NOT EXISTS(SELECT 1 FROM public.workflow_revisions v WHERE
                    v.workspace_id=r.workspace_id
                    AND v.workflow_id=r.workflow_id AND v.revision=r.revision AND
                    v.definition=r.definition
                    AND v.definition_hash=r.definition_hash AND
                    v.execution_hash=r.execution_hash
                    AND v.pinned_dependencies=r.pinned_dependencies) OR
                s.state<>'WAITING_APPROVAL' OR s.attempts<>0
                OR c.state<>'ACTIVE' OR c.expires_at<=clock_timestamp() OR
                c.scope_hash<>e.scope_hash
                OR c.policy_hash<>e.policy_hash OR
                c.state_version<>e.connection_version
                OR c.revocation_generation<>e.grant_generation THEN
                RAISE EXCEPTION 'CONNECTOR_APPROVAL_STALE' USING ERRCODE='40001';
                END IF;
            UPDATE public.connector_effects SET state=CASE WHEN approve THEN
            'APPROVED' ELSE
            'DENIED' END,
                state_version=state_version+1,approved_at=CASE WHEN approve THEN
                clock_timestamp() ELSE NULL END,
                error_code=CASE WHEN approve THEN NULL ELSE
                'CONNECTOR_APPROVAL_DENIED' END,
                updated_at=clock_timestamp() WHERE id=identity;
            UPDATE public.run_steps SET state='READY',wake_version=wake_version+1,
                available_at=clock_timestamp() WHERE id=s.id;
            INSERT INTO
            public.runtime_outbox(id,workspace_id,run_id,step_id,wake_version,
            available_at)
                VALUES(gen_random_uuid(),e.workspace_id,e.run_id,e.step_id,
                s.wake_version+1,clock_timestamp());
            INSERT INTO
            public.run_events(id,workspace_id,run_id,sequence,event_type,state,
            step_id,node_id)
                SELECT gen_random_uuid(),e.workspace_id,e.run_id,
                COALESCE(max(sequence),0)+1,
                    CASE WHEN approve THEN 'connector.approved' ELSE
                    'connector.denied'
                    END,r.state,e.step_id,e.node_id
                    FROM public.run_events WHERE run_id=e.run_id;
            INSERT INTO
            public.connector_commands(id,workspace_id,owner_user_id,target_id,action,
                idempotency_key,request_hash,result)
                VALUES(gen_random_uuid(),e.workspace_id,e.owner_user_id,
                identity,CASE WHEN approve THEN 'approve' ELSE 'deny'
                END,key,requested,jsonb_build_object('approved',approve));
        END $$
    """,
    )
    op.execute(
        f"""
        GRANT EXECUTE ON FUNCTION connector_decide(uuid,boolean,integer,text,text)
        TO {APP}
    """
    )


def _vault_functions() -> None:
    _install(
        "connector_oauth_context(text,text,uuid)",
        """
        CREATE FUNCTION connector_oauth_context(state text,session text,owner uuid)
        RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE identity uuid; BEGIN
            SELECT connection_id INTO identity FROM public.connector_oauth_states
                WHERE state_hash=state AND session_hash=session AND owner_user_id=owner
                AND consumed_at IS NULL AND expires_at>clock_timestamp();
            IF identity IS NULL THEN
                RAISE EXCEPTION 'CONNECTOR_OAUTH_STATE_INVALID' USING ERRCODE='42501'; END IF;
            RETURN public.connector_broker_connection(identity,owner,NULL,session,true);
        END $$
    """,
    )
    op.execute(f"GRANT EXECUTE ON FUNCTION connector_oauth_context(text,text,uuid) TO {BROKER}")
    _install(
        "connector_vault_load(uuid)",
        """
        CREATE FUNCTION connector_vault_load(identity uuid) RETURNS jsonb LANGUAGE
        plpgsql
        SECURITY DEFINER SET search_path=pg_catalog AS $$ DECLARE v record; BEGIN
            PERFORM public.connector_broker_connection(identity,NULL,NULL,NULL,
            true);
            SELECT * INTO v FROM public.connector_credentials WHERE
            connection_id=identity;
            IF v.connection_id IS NULL THEN RETURN NULL; END IF;
            RETURN (to_jsonb(v)-ARRAY['ciphertext','nonce','updated_at']) ||
                jsonb_build_object('ciphertext',encode(v.ciphertext,'hex'),'nonce',
                encode(v.nonce,'hex'));
        END $$
    """,
    )
    _install(
        "connector_vault_save(uuid,bytea,bytea,text,integer,timestamp with time zone)",
        """
        CREATE FUNCTION connector_vault_save(identity uuid,cipher bytea,iv bytea,key text,
            expected integer,expiry timestamp with time zone) RETURNS jsonb LANGUAGE plpgsql
        SECURITY DEFINER SET search_path=pg_catalog AS $$ DECLARE c record; v record; BEGIN
            PERFORM public.connector_broker_connection(identity,NULL,NULL,NULL,true);
            SELECT * INTO c FROM public.connector_connections WHERE id=identity FOR UPDATE;
            IF c.state NOT IN ('DRAFT','ACTIVE','PAUSED','NEEDS_AUTH') OR
            c.expires_at<=clock_timestamp() THEN
                RAISE EXCEPTION 'CONNECTOR_GRANT_UNAVAILABLE' USING ERRCODE='42501'; END IF;
            IF expected IS NULL THEN
                INSERT INTO
                public.connector_credentials(connection_id,workspace_id,owner_user_id,provider,
                    ciphertext,nonce,key_id,version,expires_at)
                    VALUES(identity,c.workspace_id,c.owner_user_id,
                    c.provider,cipher,iv,key,1,expiry) ON CONFLICT DO NOTHING RETURNING * INTO
                    v;
            ELSE
                UPDATE public.connector_credentials SET ciphertext=cipher,nonce=iv,key_id=key,
                    version=version+1,expires_at=expiry,updated_at=clock_timestamp()
                    WHERE connection_id=identity AND version=expected RETURNING * INTO v;
            END IF;
            IF v.connection_id IS NULL THEN RAISE EXCEPTION 'CONNECTOR_CREDENTIAL_CONFLICT'
            USING ERRCODE='40001'; END IF;
            RETURN public.connector_vault_load(identity);
        END $$
    """,
    )
    _install(
        "connector_vault_delete(uuid,integer)",
        """
        CREATE FUNCTION connector_vault_delete(identity uuid,expected integer) RETURNS void
        LANGUAGE plpgsql
        SECURITY DEFINER SET search_path=pg_catalog AS $$ BEGIN
            PERFORM public.connector_broker_connection(identity,NULL,NULL,NULL,true);
            DELETE FROM public.connector_credentials WHERE connection_id=identity
                AND (expected IS NULL OR version=expected);
            IF expected IS NOT NULL AND NOT FOUND THEN
                RAISE EXCEPTION 'CONNECTOR_CREDENTIAL_CONFLICT' USING ERRCODE='40001'; END IF;
        END $$
    """,
    )
    _install(
        "connector_oauth_create(text,text,uuid,bytea,bytea,text,timestamp with time zone)",
        """
        CREATE FUNCTION connector_oauth_create(state text,session text,identity uuid,
        cipher
        bytea,
            iv bytea,key text,expiry timestamp with time zone) RETURNS void LANGUAGE
            plpgsql
        SECURITY DEFINER SET search_path=pg_catalog AS $$ DECLARE c record; BEGIN
            PERFORM public.connector_broker_connection(identity,NULL,NULL,session,
            true);
            SELECT * INTO c FROM public.connector_connections WHERE id=identity FOR
            UPDATE;
            IF c.credential_source<>'oauth' OR session IS NULL OR
                (SELECT count(*) FROM public.connector_oauth_states WHERE
                connection_id=identity
                    AND consumed_at IS NULL AND expires_at>clock_timestamp())>=5
                    THEN
                RAISE EXCEPTION 'CONNECTOR_OAUTH_UNAVAILABLE' USING ERRCODE='42501';
                END IF;
            DELETE FROM public.connector_oauth_states WHERE connection_id=identity
                AND (consumed_at IS NOT NULL OR expires_at<=clock_timestamp());
            INSERT INTO
            public.connector_oauth_states(state_hash,session_hash,connection_id,
            workspace_id,
                owner_user_id,provider,ciphertext,nonce,key_id,expires_at)
                VALUES(state,session,identity,c.workspace_id,c.owner_user_id,
                c.provider,cipher,iv,key,expiry);
        END $$
    """,
    )
    _install(
        "connector_oauth_consume(text,text,uuid,uuid)",
        """
        CREATE FUNCTION connector_oauth_consume(state text,session text,owner uuid,
        identity
        uuid)
        RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog
        AS $$ DECLARE
        v record; BEGIN
            PERFORM public.connector_broker_connection(identity,owner,NULL,session,
            true);
            UPDATE public.connector_oauth_states SET consumed_at=clock_timestamp()
                WHERE state_hash=state AND session_hash=session AND
                connection_id=identity
                AND owner_user_id=owner AND consumed_at IS NULL AND
                expires_at>clock_timestamp()
                RETURNING * INTO v;
            IF v.state_hash IS NULL THEN RAISE EXCEPTION
            'CONNECTOR_OAUTH_STATE_INVALID' USING
            ERRCODE='42501'; END IF;
            RETURN (to_jsonb(v)-ARRAY['ciphertext','nonce','created_at',
            'consumed_at']) ||
                jsonb_build_object('ciphertext',encode(v.ciphertext,'hex'),'nonce',
                encode(v.nonce,'hex'));
        END $$
    """,
    )
    for signature in (
        "connector_vault_load(uuid)",
        "connector_vault_save(uuid,bytea,bytea,text,integer,timestamp with time zone)",
        "connector_vault_delete(uuid,integer)",
        "connector_oauth_create(text,text,uuid,bytea,bytea,text,timestamp with time zone)",
        "connector_oauth_consume(text,text,uuid,uuid)",
    ):
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO {BROKER}")


def _replace(name: str, arguments: str, before: str, after: str) -> None:
    op.execute(f"""
        DO $migration$ DECLARE original text; BEGIN
            original=pg_get_functiondef('public.{name}({arguments})'::regprocedure);
            IF strpos(original,'{before.replace("'", "''")}')=0 THEN
                RAISE EXCEPTION 'Connector migration prerequisite differs'; END IF;
            EXECUTE replace(original,'{before.replace("'", "''")}','{after.replace("'", "''")}');
        END $migration$
    """)


def _purge() -> None:
    for name, arguments in SNAPSHOTS:
        op.execute(f"""
        DO $migration$ DECLARE original text; principal text; BEGIN
            original=pg_get_functiondef('public.{name}({arguments})'::regprocedure);
            SELECT pg_get_userbyid(proowner) INTO principal FROM pg_proc
                WHERE oid='public.{name}({arguments})'::regprocedure;
            EXECUTE
            replace(original,'FUNCTION public.{name}(',
                'FUNCTION public.{name}_before_connectors(');
            EXECUTE
            format('ALTER FUNCTION public.{name}_before_connectors({arguments}) '
                'OWNER TO %I',principal);
            REVOKE ALL ON FUNCTION public.{name}_before_connectors({arguments})
            FROM PUBLIC;
        END $migration$
    """)
    _replace(
        "runtime_snapshot_guard",
        "",
        "(OLD.state='READY' AND NEW.state IN ('RUNNING','FAILED','CANCELLED'))",
        "(OLD.state='READY' AND NEW.state IN ('RUNNING','WAITING_APPROVAL','FAILED','CANCELLED')) "
        "OR (OLD.state='WAITING_APPROVAL' AND NEW.state IN ('READY','FAILED','CANCELLED'))",
    )
    for table in TABLES:
        for role in (ARCHIVER, PURGER):
            op.execute(f"GRANT SELECT(workspace_id) ON {table} TO {role}")
            op.execute(
                f"CREATE POLICY {table}_{role}_counts ON {table} FOR SELECT TO {role} USING(true)"
            )
        op.execute(f"GRANT DELETE ON {table} TO {PURGER}")
        op.execute(
            f"""
        CREATE POLICY {table}_purge_delete ON {table} FOR DELETE TO {PURGER}
        USING(public.operations_purge_authorized(workspace_id))
    """
        )
    counts = (
        ",".join(
            f"'{table}',(SELECT count(*) FROM public.{table} WHERE workspace_id=scope)"
            for table in TABLES
        )
        + ","
    )
    before = "'record_counts',jsonb_build_object("
    for name, arguments in SNAPSHOTS[:2]:
        _replace(name, arguments, before, before + counts)
    ordered = (
        "connector_oauth_states",
        "connector_credentials",
        "connector_quotas",
        "connector_commands",
        "connector_effects",
        "connector_connections",
    )
    deletes = (
        "\n".join(
            f"DELETE FROM public.{table} WHERE workspace_id=c.workspace_id;" for table in ordered
        )
        + "\n"
    )
    _replace(
        "operations_purge_delete_content",
        "uuid,uuid",
        "DELETE FROM public.json_trigger_commands",
        deletes + "DELETE FROM public.json_trigger_commands",
    )
    extra = " OR ".join(
        f"EXISTS(SELECT 1 FROM public.{table} WHERE workspace_id=c.workspace_id)"
        for table in TABLES
    )
    _replace(
        "operations_purge_delete_content",
        "uuid,uuid",
        "IF EXISTS(SELECT 1 FROM public.json_trigger_commands",
        "IF " + extra + " OR EXISTS(SELECT 1 FROM public.json_trigger_commands",
    )
    before = "c.content_deleted_at IS NULL OR EXISTS(SELECT 1 FROM public.json_trigger_commands"
    _replace(
        "operations_purge_complete",
        "uuid,uuid",
        before,
        "c.content_deleted_at IS NULL OR "
        + extra
        + " OR EXISTS(SELECT 1 FROM public.json_trigger_commands",
    )


def _readiness(value: str) -> None:
    op.execute(f"""
        CREATE OR REPLACE FUNCTION conceptflowai_schema_revision() RETURNS text
        LANGUAGE sql STABLE SET search_path=pg_catalog AS $$ SELECT '{value}'::text
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION conceptflowai_schema_revision() FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION conceptflowai_schema_revision() TO {APP}")


def _timer_policy() -> None:
    original: object = (
        op.get_bind()
        .exec_driver_sql(
            "SELECT pg_get_expr(polwithcheck,polrelid) FROM pg_policy "
            "WHERE polname='runs_json_timer_admit' AND polrelid='public.runs'::regclass"
        )
        .scalar_one()
    )
    if not isinstance(original, str) or "python.function" not in original:
        raise RuntimeError("Connector timer policy prerequisite differs")
    encoded = original.replace("'", "''")
    _install(
        "connector_timer_policy_before()",
        f"""
        CREATE FUNCTION connector_timer_policy_before() RETURNS text
        LANGUAGE sql SET search_path=pg_catalog AS $snapshot$
            SELECT '{encoded}'::text
        $snapshot$
    """,
    )
    op.execute("""
        ALTER POLICY runs_json_timer_admit ON runs WITH CHECK(
            state='QUEUED' AND state_version=1 AND outputs IS NULL AND error_code IS
            NULL
            AND started_at IS NULL AND finished_at IS NULL AND EXISTS(
                SELECT 1 FROM public.json_trigger_commands c
                JOIN public.json_triggers t ON t.id=c.trigger_id AND
                t.workspace_id=c.workspace_id
                    AND t.owner_user_id=c.owner_user_id
                JOIN public.workflow_revisions v ON v.workspace_id=t.workspace_id
                    AND v.workflow_id=t.workflow_id AND v.revision=t.revision
                WHERE c.run_id=runs.id AND c.kind='timer' AND c.state='ADMITTING'
                    AND c.trigger_version=t.state_version AND
                    c.scope_hash=t.scope_hash
                    AND t.kind='timer' AND t.state='ACTIVE'
                    AND public.workflow_active(t.workflow_id,t.workspace_id)
                    AND EXISTS(SELECT 1 FROM public.memberships m JOIN public.users
                    u
                        ON u.id=m.user_id WHERE m.workspace_id=t.workspace_id
                        AND m.user_id=t.owner_user_id AND u.active
                        AND m.role IN ('owner','admin','builder'))
                    AND runs.workspace_id=t.workspace_id AND
                    runs.workflow_id=t.workflow_id
                    AND runs.revision=t.revision AND
                    runs.initiator_user_id=t.owner_user_id
                    AND runs.definition=v.definition AND
                    runs.definition_hash=v.definition_hash
                    AND t.definition_hash=v.definition_hash AND
                    runs.execution_hash=v.execution_hash
                    AND t.execution_hash=v.execution_hash AND
                    runs.pinned_dependencies=v.pinned_dependencies
                    AND runs.inputs=t.inputs AND runs.artifact_snapshots='[]'::jsonb
                    AND runs.max_attempts=1
                    AND
                    runs.expires_at<=runs.created_at+make_interval(secs=>t.run_timeout_seconds)
                    AND runs.idempotency_key='json-trigger:'||replace(c.id::text,'-',
                    '')
                    AND NOT public.scheduling_workflow_busy(t.workspace_id,
                    t.workflow_id)
                    AND jsonb_array_length(v.definition->'nodes') BETWEEN 1 AND 100
                    AND NOT EXISTS(SELECT 1 FROM
                    jsonb_array_elements(v.definition->'nodes') n
                        WHERE COALESCE(n->>'type','') NOT IN ('python.function',
                        'connector.operation')
                            OR COALESCE(n->>'type_version','') IS DISTINCT FROM
                            '1.0.0'
                            OR (n->>'type'='python.function' AND
                                COALESCE(n->'config'->>'approved_source_hash',
                                '')!~'^[0-9a-f]{64}$'))
                    AND jsonb_array_length(runs.connector_snapshots)=(
                        SELECT count(DISTINCT n->'config'->>'connection_alias')
                        FROM jsonb_array_elements(v.definition->'nodes') n
                        WHERE n->>'type'='connector.operation')
                    AND NOT EXISTS(SELECT 1 FROM
                    jsonb_array_elements(runs.connector_snapshots) s
                        LEFT JOIN public.connector_connections g ON
                        g.id=(s->>'connection_id')::uuid
                        WHERE g.id IS NULL OR g.workspace_id<>t.workspace_id
                            OR g.owner_user_id<>t.owner_user_id OR g.state<>'ACTIVE'
                            OR g.expires_at<=clock_timestamp()
                            OR g.scope_hash IS DISTINCT FROM s->>'scope_hash'
                            OR g.policy_hash IS DISTINCT FROM s->>'policy_hash'
                            OR g.state_version IS DISTINCT FROM
                            (s->>'connection_version')::integer
                            OR g.revocation_generation IS DISTINCT FROM
                            (s->>'grant_generation')::integer)
            ))
    """)


def downgrade() -> None:
    op.execute(f"REVOKE EXECUTE ON FUNCTION workspace_active(uuid) FROM {HELPER}")
    op.execute("DROP TRIGGER connector_run_snapshot_guard ON runs")
    op.execute("DROP FUNCTION connector_run_snapshot_guard()")
    op.execute("""
        DO $$ BEGIN EXECUTE 'ALTER POLICY runs_json_timer_admit ON runs WITH CHECK (' ||
            public.connector_timer_policy_before() || ')'; END $$
    """)
    op.execute("DROP FUNCTION connector_timer_policy_before()")
    for table in TABLES:
        op.execute(
            f"""
        DO $$ BEGIN IF EXISTS(SELECT 1 FROM {table}) THEN RAISE EXCEPTION
        'Cannot downgrade retained connector authority, ciphertext or history'; END
        IF; END $$
    """
        )
    op.execute(
        """
        DO $$ BEGIN IF EXISTS(SELECT 1 FROM runs WHERE connector_snapshots<>'[]'::jsonb) OR
        EXISTS(SELECT 1 FROM run_steps WHERE state='WAITING_APPROVAL') THEN RAISE EXCEPTION
        'Cannot downgrade retained connector runs'; END IF; END $$
    """
    )
    for name, arguments in SNAPSHOTS:
        op.execute(f"""
        DO $migration$ DECLARE original text; BEGIN
            original=pg_get_functiondef('public.{name}_before_connectors({arguments})'::regprocedure);
            EXECUTE
            replace(original,'FUNCTION public.{name}_before_connectors(',
                'FUNCTION public.{name}(');
        END $migration$
    """)
        op.execute(f"DROP FUNCTION public.{name}_before_connectors({arguments})")
    for signature in (
        "connector_retire_effects(uuid,text,text,timestamp with time zone)",
        "connector_oauth_context(text,text,uuid)",
        "connector_oauth_consume(text,text,uuid,uuid)",
        "connector_oauth_create(text,text,uuid,bytea,bytea,text,timestamp with time zone)",
        "connector_vault_delete(uuid,integer)",
        "connector_vault_save(uuid,bytea,bytea,text,integer,timestamp with time zone)",
        "connector_vault_load(uuid)",
        "connector_decide(uuid,boolean,integer,text,text)",
        "connector_broker_settle(uuid,uuid,uuid,uuid,text,jsonb,text)",
        "connector_broker_dispatch(uuid,uuid,uuid,uuid)",
        "connector_broker_context(uuid,uuid,uuid)",
        "connector_broker_connection(uuid,uuid,uuid,text,boolean)",
        "connector_transition(uuid,text,integer,text,text)",
        "connector_pointer(jsonb,text)",
        "connector_member(uuid,uuid)",
    ):
        op.execute(f"DROP FUNCTION {signature}")
    for table in ("connector_connections", "connector_effects"):
        op.execute(f"DROP TRIGGER connector_snapshot_guard ON {table}")
    op.execute("DROP TRIGGER connector_effect_stage_guard ON connector_effects")
    op.execute("DROP FUNCTION connector_effect_stage_guard()")
    op.execute("DROP FUNCTION connector_snapshot_guard()")
    for table in (
        "workflow_revisions",
        "users",
        "memberships",
        "workspaces",
        "auth_sessions",
        "runs",
        "run_steps",
        "step_attempts",
        "run_events",
    ):
        op.execute(f"DROP POLICY {table}_connector_projection ON {table}")
        op.execute(f"REVOKE ALL ON {table} FROM {HELPER}")
    op.execute("DROP POLICY runs_connector_lock ON runs")
    op.execute("DROP POLICY run_steps_connector_approval ON run_steps")
    for table in ("runtime_outbox", "run_events"):
        op.execute(f"DROP POLICY {table}_connector_wake ON {table}")
    op.execute(f"REVOKE ALL ON runtime_outbox FROM {HELPER}")
    for table in (
        "connector_oauth_states",
        "connector_credentials",
        "connector_quotas",
        "connector_commands",
        "connector_effects",
        "connector_connections",
    ):
        op.drop_table(table)
    op.execute("ALTER TABLE runs DROP COLUMN connector_snapshots")
    op.execute("ALTER TABLE run_steps DROP CONSTRAINT ck_run_steps_state")
    op.execute(
        """
        ALTER TABLE run_steps ADD CONSTRAINT ck_run_steps_state CHECK(state IN
        ('PENDING','READY','RUNNING','RETRY_WAIT','SUCCEEDED','FAILED','CANCELLED'))
    """
    )
    _readiness(down_revision or "")
