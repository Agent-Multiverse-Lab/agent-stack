"""持久化定时触发意图和恢复索引。"""

import sqlalchemy as sa
from alembic import op

revision = "0052_schedule_occurrences"
down_revision = "0051_runtime_cleanup"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_schedule_occurrence",
        sa.Column("occurrence_id", sa.String(36), primary_key=True),
        sa.Column("schedule_id", sa.String(32), sa.ForeignKey("agent_schedule.schedule_id", ondelete="CASCADE"), nullable=False),
        sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("error", sa.Text),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("schedule_id", "scheduled_for", name="uq_agent_schedule_occurrence_due"),
        sa.CheckConstraint(
            "status IN ('dispatching', 'submitted', 'skipped', 'cancelled', 'failed')",
            name="ck_agent_schedule_occurrence_status",
        ),
    )
    op.create_index("ix_agent_schedule_recovery", "agent_schedule_occurrence", ["status", "updated_at", "occurrence_id"])


def downgrade() -> None:
    op.drop_table("agent_schedule_occurrence")
