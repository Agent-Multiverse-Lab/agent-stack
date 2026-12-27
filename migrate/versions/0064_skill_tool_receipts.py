"""保存执行内可幂等重放的 Skill 安装建议与改进线索。"""

import sqlalchemy as sa
from alembic import op

revision = "0064_skill_tool_receipts"
down_revision = "0061_parity_merge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "skill_tool_receipt",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("run_id", sa.String(64), sa.ForeignKey("agent_run.id", ondelete="CASCADE"), nullable=False),
        sa.Column("tool_call_id", sa.String(256), nullable=False),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("arguments", sa.JSON(), nullable=False),
        sa.Column("slug", sa.String(64)),
        sa.Column("draft_id", sa.String(32)),
        sa.Column("confirmed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("run_id", "tool_call_id", name="uq_skill_tool_receipt_call"),
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_table("skill_tool_receipt")
