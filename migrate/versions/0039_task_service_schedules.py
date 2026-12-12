"""为已有知识任务增加执行租约，保存 Agent 调度计划。"""

import sqlalchemy as sa
from alembic import op

revision = "0039_task_service_schedules"
down_revision = "0038_model_provider_api_key_env"
branch_labels = None
depends_on = None


def upgrade():
    # Worker 在空库上也会执行 metadata.create_all，允许已建表的环境补登记迁移。
    inspector = sa.inspect(op.get_bind())
    existing = {col["name"] for col in inspector.get_columns("knowledge_task")}
    for column in (
        sa.Column("stage", sa.String(32)),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("lease_token", sa.String(32)),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("cancel_requested", sa.Boolean, nullable=False, server_default=sa.false()),
    ):
        if column.name not in existing:
            op.add_column("knowledge_task", column)
    op.create_index(
        "ix_knowledge_task_dispatch",
        "knowledge_task",
        ["status", "lease_expires_at", "created_at"],
        if_not_exists=True,
    )
    op.create_index(
        "ix_knowledge_task_owner", "knowledge_task", ["uid", "created_at", "task_id"], if_not_exists=True
    )
    if not inspector.has_table("agent_schedule"):
        op.create_table(
            "agent_schedule",
            sa.Column("schedule_id", sa.String(32), primary_key=True),
            sa.Column("uid", sa.String(128), sa.ForeignKey("user.uid", ondelete="CASCADE"), nullable=False),
            sa.Column("thread_id", sa.String(64), nullable=False),
            sa.Column("agent_id", sa.String(128), nullable=False),
            sa.Column("query", sa.Text, nullable=False),
            sa.Column("model_spec", sa.String(512)),
            sa.Column("next_fire_at", sa.DateTime(timezone=True)),
            sa.Column("interval_minutes", sa.Integer),
            sa.Column("enabled", sa.Boolean, nullable=False),
            sa.Column("last_fire_at", sa.DateTime(timezone=True)),
            sa.Column("last_request_id", sa.String(128)),
            sa.Column("last_error", sa.Text),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )
    op.create_index("ix_agent_schedule_uid", "agent_schedule", ["uid"], if_not_exists=True)
    op.create_index("ix_agent_schedule_due", "agent_schedule", ["enabled", "next_fire_at"], if_not_exists=True)


def downgrade():
    op.drop_table("agent_schedule")
    op.drop_index("ix_knowledge_task_owner", table_name="knowledge_task")
    op.drop_index("ix_knowledge_task_dispatch", table_name="knowledge_task")
    for name in ("cancel_requested", "attempts", "lease_expires_at", "lease_token", "started_at", "stage"):
        op.drop_column("knowledge_task", name)
