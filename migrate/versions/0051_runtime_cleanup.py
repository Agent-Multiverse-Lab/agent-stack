"""持久化 Docker 和检查点清理责任，旧终态仍由沙箱按标签巡检。"""

import sqlalchemy as sa
from alembic import op

revision = "0051_runtime_cleanup"
down_revision = "0050_cooperation_runtime"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_run", sa.Column("checkpoint_cleanup_pending", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_index(
        "ix_agent_run_checkpoint_pending_thread", "agent_run", ["thread_id"],
        postgresql_where=sa.text("checkpoint_cleanup_pending IS TRUE"),
        sqlite_where=sa.text("checkpoint_cleanup_pending IS TRUE"),
    )
    op.add_column("agent_run", sa.Column("runtime_cleanup_pending", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_index(
        "ix_agent_run_cleanup_pending_thread", "agent_run", ["thread_id"],
        postgresql_where=sa.text("runtime_cleanup_pending IS TRUE"),
        sqlite_where=sa.text("runtime_cleanup_pending IS TRUE"),
    )


def downgrade() -> None:
    op.drop_index("ix_agent_run_checkpoint_pending_thread", table_name="agent_run")
    op.drop_column("agent_run", "checkpoint_cleanup_pending")
    op.drop_index("ix_agent_run_cleanup_pending_thread", table_name="agent_run")
    op.drop_column("agent_run", "runtime_cleanup_pending")
