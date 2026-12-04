"""扩展 AgentRunRequest 生命周期字段与单会话唯一 Steer 约束。"""

import sqlalchemy as sa
from alembic import op

revision = "0037_request_dispatch_lifecycle"
down_revision = "0036_request_model_spec"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "agent_run_request",
        sa.Column(
            "dispatched_run_id",
            sa.String(64),
            nullable=True,
            comment="已派发的 AgentRun ID",
        ),
    )
    op.add_column(
        "agent_run_request",
        sa.Column(
            "dispatched_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="派发为 AgentRun 的时间",
        ),
    )
    op.add_column(
        "agent_run_request",
        sa.Column(
            "error",
            sa.Text(),
            nullable=True,
            comment="请求失败或拒绝时的错误信息",
        ),
    )
    op.add_column(
        "agent_run_request",
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.execute(
        """
        UPDATE agent_run_request AS req
        SET dispatched_run_id = run.id,
            dispatched_at = COALESCE(req.dispatched_at, run.created_at)
        FROM agent_run AS run
        WHERE req.status = 'dispatched'
          AND req.dispatched_run_id IS NULL
          AND run.request_id = req.request_id
        """
    )
    op.execute(
        """
        WITH ranked AS (
            SELECT request_id,
                   ROW_NUMBER() OVER (
                       PARTITION BY thread_id
                       ORDER BY queue_seq ASC NULLS LAST, created_at ASC, request_id ASC
                   ) AS rn
            FROM agent_run_request
            WHERE status = 'queued' AND dispatch_policy = 'steer'
        )
        UPDATE agent_run_request
        SET dispatch_policy = 'enqueue'
        WHERE request_id IN (SELECT request_id FROM ranked WHERE rn > 1)
        """
    )
    op.create_foreign_key(
        "fk_agent_run_request_dispatched_run",
        "agent_run_request",
        "agent_run",
        ["dispatched_run_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_agent_run_request_dispatched_run_id",
        "agent_run_request",
        ["dispatched_run_id"],
    )
    op.create_index(
        "uq_agent_run_request_one_queued_steer_per_thread",
        "agent_run_request",
        ["thread_id"],
        unique=True,
        postgresql_where=sa.text("status = 'queued' AND dispatch_policy = 'steer'"),
        sqlite_where=sa.text("status = 'queued' AND dispatch_policy = 'steer'"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_agent_run_request_one_queued_steer_per_thread",
        table_name="agent_run_request",
    )
    op.drop_index(
        "ix_agent_run_request_dispatched_run_id",
        table_name="agent_run_request",
    )
    op.drop_constraint(
        "fk_agent_run_request_dispatched_run",
        "agent_run_request",
        type_="foreignkey",
    )
    op.drop_column("agent_run_request", "updated_at")
    op.drop_column("agent_run_request", "error")
    op.drop_column("agent_run_request", "dispatched_at")
    op.drop_column("agent_run_request", "dispatched_run_id")
