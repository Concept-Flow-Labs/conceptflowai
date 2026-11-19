"""Private notification read receipts; source state remains authoritative.

Revision ID: 0013_notifications
Revises: 0012_connections
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013_notifications"
down_revision: str | None = "0012_connections"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "notification_reads",
        sa.Column(
            "workspace_id",
            sa.Uuid(),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "recipient_user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("event_key", sa.String(64), primary_key=True),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("event_key ~ '^[0-9a-f]{64}$'", name="ck_notification_read_key"),
    )
    op.execute("ALTER TABLE notification_reads ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE notification_reads FORCE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON notification_reads FROM PUBLIC")
    op.execute("GRANT SELECT,INSERT,DELETE ON notification_reads TO conceptflowai_app")
    actor = "NULLIF(current_setting('app.user_id',true),'')::uuid"
    owned = (
        f"recipient_user_id={actor} AND workspace_active(workspace_id) AND EXISTS("
        "SELECT 1 FROM memberships m JOIN users u ON u.id=m.user_id "
        f"WHERE m.workspace_id=notification_reads.workspace_id AND m.user_id={actor} AND u.active)"
    )
    op.execute(
        "CREATE POLICY notification_read_select ON notification_reads FOR SELECT "
        f"TO conceptflowai_app USING({owned})"
    )
    op.execute(
        "CREATE POLICY notification_read_insert ON notification_reads FOR INSERT "
        f"TO conceptflowai_app WITH CHECK({owned} AND workspace_write_active(workspace_id) "
        "AND read_at<=clock_timestamp())"
    )
    op.execute(
        "CREATE POLICY notification_read_delete ON notification_reads FOR DELETE "
        f"TO conceptflowai_app USING({owned} AND workspace_write_active(workspace_id))"
    )


def downgrade() -> None:
    op.drop_table("notification_reads")
