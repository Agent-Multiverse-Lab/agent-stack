"""保留已停止协作树中尚未派发的队列暂停状态。"""

import sqlalchemy as sa
from alembic import op

revision = "0053_cooperation_queue_pause"
down_revision = "0052_schedule_occurrences"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_session", sa.Column("queue_paused", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.execute("""
        UPDATE agent_session SET queue_paused = true
        WHERE deleted_at IS NULL AND EXISTS (
            SELECT 1 FROM agent_session AS root
            WHERE root.uid = agent_session.uid AND root.deleted_at IS NULL
              AND root.thread_id = COALESCE(agent_session.tree_root_thread_id, agent_session.thread_id)
              AND root.cooperation_stopped
        ) AND EXISTS (
            SELECT 1 FROM agent_run_request AS pending
            WHERE pending.uid = agent_session.uid AND pending.thread_id = agent_session.thread_id
              AND pending.status = 'queued'
        )
    """)


def downgrade() -> None:
    op.drop_column("agent_session", "queue_paused")
