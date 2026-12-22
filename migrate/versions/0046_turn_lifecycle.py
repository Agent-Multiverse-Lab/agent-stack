"""记录 Turn 当前执行、最终结果与等待点，保留历史无输出的让位记录。"""

import sqlalchemy as sa
from alembic import op

revision = "0046_turn_lifecycle"
down_revision = "0045_knowledge_workbench"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_turn", sa.Column("current_run_id", sa.String(64)))
    op.add_column("agent_turn", sa.Column("result_run_id", sa.String(64)))
    op.add_column("agent_turn", sa.Column("waitpoint", sa.JSON(none_as_null=True)))
    # 旧版人工恢复沿 created_by_run_id 串联。优先选择链尾，避免同一秒创建的前驱覆盖后继。
    op.execute("""
        UPDATE agent_turn SET current_run_id = (
            SELECT r.id FROM agent_run r
            WHERE r.turn_id = agent_turn.id
              AND NOT EXISTS (
                  SELECT 1 FROM agent_run child
                  WHERE child.turn_id = r.turn_id AND child.run_type = 'resume'
                    AND child.created_by_run_id = r.id
              )
            ORDER BY r.created_at DESC, r.id DESC LIMIT 1
        )
    """)
    op.execute("""
        UPDATE agent_turn SET result_run_id = current_run_id
        WHERE status = 'completed' AND EXISTS (
            SELECT 1 FROM agent_run r JOIN message m ON m.id = r.output_message_id
            WHERE r.id = agent_turn.current_run_id AND r.agent_status = 'completed'
              AND m.agent_run_id = r.id AND m.agent_session_id = r.agent_session_id
              AND m.role IN ('ai', 'assistant')
        )
    """)
    postgres = op.get_context().dialect.name == "postgresql"
    build = "json_build_object" if postgres else "json_object"
    op.execute(f"""
        UPDATE agent_turn SET waitpoint = {build}('run_id', current_run_id, 'kind', 'human')
        WHERE status = 'waiting' AND current_run_id IS NOT NULL
    """)
    if postgres:
        op.create_unique_constraint("uq_agent_run_turn_id", "agent_run", ["turn_id", "id"])
        op.create_check_constraint(
            "ck_agent_turn_result_current", "agent_turn",
            "result_run_id IS NULL OR (status = 'completed' AND current_run_id IS NOT NULL AND result_run_id = current_run_id)",
        )
        for key in ("current", "result"):
            op.create_foreign_key(
                f"fk_agent_turn_{key}_run", "agent_turn", "agent_run",
                ["id", f"{key}_run_id"], ["turn_id", "id"], deferrable=True, initially="DEFERRED",
            )
    else:
        # SQLite 不重建有外键引用的旧表，归属和终态由服务校验。
        op.create_index("uq_agent_run_turn_id", "agent_run", ["turn_id", "id"], unique=True)


def downgrade() -> None:
    if op.get_context().dialect.name == "postgresql":
        for key in ("current", "result"):
            op.drop_constraint(f"fk_agent_turn_{key}_run", "agent_turn", type_="foreignkey")
        op.drop_constraint("ck_agent_turn_result_current", "agent_turn", type_="check")
        op.drop_constraint("uq_agent_run_turn_id", "agent_run", type_="unique")
    else:
        op.drop_index("uq_agent_run_turn_id", table_name="agent_run")
    for column in ("waitpoint", "result_run_id", "current_run_id"):
        op.drop_column("agent_turn", column)
