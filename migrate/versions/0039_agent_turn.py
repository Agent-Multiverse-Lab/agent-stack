"""持久化 Turn 归属和沙箱回收确认。"""

import sqlalchemy as sa
from alembic import op

revision = "0039_agent_turn"
down_revision = "0038_model_provider_api_key_env"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_run", sa.Column("turn_id", sa.String(64), nullable=True))
    op.add_column("agent_run", sa.Column("sandbox_backend", sa.String(16), nullable=True))
    # 只沿同一用户的真实父链回填。孤儿、断链或历史脏数据保留独立归属。
    op.execute("""
        WITH RECURSIVE lineage (id, uid, root_id) AS (
            SELECT id, uid, id FROM agent_run WHERE run_type = 'chat'
            UNION ALL
            SELECT child.id, child.uid, lineage.root_id
            FROM agent_run child JOIN lineage
              ON child.created_by_run_id = lineage.id AND child.uid = lineage.uid
            WHERE child.run_type IN ('resume', 'subagent')
        )
        UPDATE agent_run SET turn_id = lineage.root_id
        FROM lineage WHERE agent_run.id = lineage.id
    """)
    op.execute("UPDATE agent_run SET turn_id = id WHERE turn_id IS NULL")
    if op.get_bind().dialect.name != "sqlite":
        op.alter_column("agent_run", "turn_id", existing_type=sa.String(64), nullable=False)
    op.create_index("ix_agent_run_turn_id", "agent_run", ["turn_id"])
    op.create_index(
        "ix_agent_run_sandbox_pending", "agent_run", ["sandbox_backend"],
        postgresql_where=sa.text("sandbox_backend IS NOT NULL"),
        sqlite_where=sa.text("sandbox_backend IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_agent_run_sandbox_pending", table_name="agent_run")
    op.drop_index("ix_agent_run_turn_id", table_name="agent_run")
    op.drop_column("agent_run", "sandbox_backend")
    op.drop_column("agent_run", "turn_id")
