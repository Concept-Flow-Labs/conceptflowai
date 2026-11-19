"""Create identity/session records and the personal workspace tenant boundary.

Revision ID: 0001_identity_and_tenancy
Revises:
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001_identity_and_tenancy"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RUNTIME_ROLE = "conceptflowai_app"
CURRENT_USER_ID = "NULLIF(current_setting('app.user_id', true), '')::uuid"
CURRENT_WORKSPACE_ID = "NULLIF(current_setting('app.workspace_id', true), '')::uuid"


def upgrade() -> None:
    if not op.get_context().as_sql:
        connection = op.get_bind()
        role = connection.execute(
            sa.text(
                "SELECT rolsuper, rolbypassrls, rolcreatedb, rolcreaterole "
                "FROM pg_roles WHERE rolname = :role"
            ),
            {"role": RUNTIME_ROLE},
        ).first()
        if role is None or any(role):
            raise RuntimeError("Provision the unprivileged conceptflowai_app role before migrating")
        if connection.scalar(sa.text("SELECT current_user")) == RUNTIME_ROLE:
            raise RuntimeError("Migrations require a separate migration principal")

    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("oidc_issuer", sa.Text(), nullable=False),
        sa.Column("oidc_subject", sa.Text(), nullable=False),
        sa.Column("email", sa.Text(), nullable=True),
        sa.Column("email_verified", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("oidc_issuer", "oidc_subject", name="uq_users_oidc_identity"),
    )
    op.create_table(
        "auth_sessions",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("csrf_token", sa.String(128), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index("ix_auth_sessions_user_id", "auth_sessions", ["user_id"])
    op.create_index("ix_auth_sessions_expires_at", "auth_sessions", ["expires_at"])
    op.create_table(
        "oidc_login_attempts",
        sa.Column("state_hash", sa.String(64), primary_key=True),
        sa.Column("browser_hash", sa.String(64), nullable=False),
        sa.Column("nonce", sa.String(128), nullable=False),
        sa.Column("code_verifier", sa.String(128), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_oidc_login_attempts_expires_at", "oidc_login_attempts", ["expires_at"])
    op.create_table(
        "workspaces",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("owner_user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("owner_role", sa.String(16), nullable=False, server_default="owner"),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("owner_user_id", name="uq_workspaces_personal_owner"),
        sa.CheckConstraint("owner_role = 'owner'", name="ck_workspaces_owner_role"),
    )
    op.create_table(
        "memberships",
        sa.Column(
            "workspace_id",
            sa.Uuid(),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("role", sa.String(16), nullable=False),
        sa.UniqueConstraint(
            "workspace_id", "user_id", "role", name="uq_memberships_role_reference"
        ),
        sa.CheckConstraint(
            "role IN ('owner', 'admin', 'builder', 'operator', 'viewer')",
            name="ck_memberships_role",
        ),
    )
    op.create_index(
        "uq_memberships_workspace_owner",
        "memberships",
        ["workspace_id"],
        unique=True,
        postgresql_where=sa.text("role = 'owner'"),
    )
    op.create_foreign_key(
        "fk_workspaces_owner_membership",
        "workspaces",
        "memberships",
        ["id", "owner_user_id", "owner_role"],
        ["workspace_id", "user_id", "role"],
        deferrable=True,
        initially="DEFERRED",
    )

    for table in ("users", "auth_sessions", "oidc_login_attempts", "workspaces", "memberships"):
        op.execute(f"REVOKE ALL ON TABLE {table} FROM PUBLIC")
    op.execute("GRANT USAGE ON SCHEMA public TO conceptflowai_app")
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE "
        "users, auth_sessions, oidc_login_attempts TO conceptflowai_app"
    )
    op.execute("GRANT SELECT, INSERT ON TABLE workspaces, memberships TO conceptflowai_app")
    for table in ("workspaces", "memberships"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    active_user = f"EXISTS (SELECT 1 FROM users WHERE id = {CURRENT_USER_ID} AND active)"
    workspace_scope = f"({CURRENT_WORKSPACE_ID} IS NULL OR workspace_id = {CURRENT_WORKSPACE_ID})"
    op.execute(
        "CREATE POLICY memberships_read ON memberships FOR SELECT TO conceptflowai_app "
        f"USING (user_id = {CURRENT_USER_ID} AND {workspace_scope} AND {active_user})"
    )
    # The owner foreign key and unique-owner index together guarantee that this
    # policy cannot attach the caller to somebody else's existing workspace.
    op.execute(
        "CREATE POLICY memberships_create_owner ON memberships FOR INSERT TO conceptflowai_app "
        f"WITH CHECK (user_id = {CURRENT_USER_ID} AND role = 'owner' "
        f"AND {workspace_scope} AND {active_user})"
    )
    op.execute(
        "CREATE POLICY workspaces_read ON workspaces FOR SELECT TO conceptflowai_app "
        f"USING (({CURRENT_WORKSPACE_ID} IS NULL OR id = {CURRENT_WORKSPACE_ID}) "
        "AND EXISTS (SELECT 1 FROM memberships WHERE memberships.workspace_id = workspaces.id "
        f"AND memberships.user_id = {CURRENT_USER_ID}))"
    )
    op.execute(
        "CREATE POLICY workspaces_create_personal ON workspaces FOR INSERT TO conceptflowai_app "
        f"WITH CHECK (owner_user_id = {CURRENT_USER_ID} AND {active_user} "
        f"AND ({CURRENT_WORKSPACE_ID} IS NULL OR id = {CURRENT_WORKSPACE_ID}))"
    )


def downgrade() -> None:
    # Workspace SELECT references memberships, so remove policies before their
    # referenced tables rather than using an indiscriminate DROP ... CASCADE.
    op.execute("DROP POLICY workspaces_read ON workspaces")
    op.execute("DROP POLICY workspaces_create_personal ON workspaces")
    op.execute("DROP POLICY memberships_read ON memberships")
    op.execute("DROP POLICY memberships_create_owner ON memberships")
    op.drop_constraint("fk_workspaces_owner_membership", "workspaces", type_="foreignkey")
    op.drop_table("memberships")
    op.drop_table("workspaces")
    op.drop_table("oidc_login_attempts")
    op.drop_table("auth_sessions")
    op.drop_table("users")
