"""同一 Run 内，审批恢复后的新模型声明可以复用工具调用编号。"""

import sqlalchemy as sa
from alembic import op

revision = "0006_tool_declaration"
down_revision = "0005_tool_execution"
branch_labels = None
depends_on = None

_TOOLS = sa.text("role = 'tool' AND operation_id IS NOT NULL")


def upgrade() -> None:
    # 消息 ID 为正整数。缺失与 JSON null 都使用同一个占位值，避免 NULL 绕过唯一性。
    op.create_index(
        "uq_message_run_tool_declaration", "message",
        ["agent_run_id", "operation_id", sa.text("COALESCE(msg_metadata ->> 'source_model_message_id', '0')")],
        unique=True, postgresql_where=_TOOLS, sqlite_where=_TOOLS,
    )
    op.drop_index("uq_message_run_tool_operation", table_name="message")


def downgrade() -> None:
    # 先恢复旧约束。若已有不同声明复用编号，数据库会拒绝降级，保留所有执行记录。
    op.create_index(
        "uq_message_run_tool_operation", "message", ["agent_run_id", "operation_id"],
        unique=True, postgresql_where=_TOOLS, sqlite_where=_TOOLS,
    )
    op.drop_index("uq_message_run_tool_declaration", table_name="message")
