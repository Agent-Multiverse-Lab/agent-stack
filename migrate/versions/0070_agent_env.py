"""按用户保存加密的 Agent 环境变量。"""

import sqlalchemy as sa
from alembic import op

revision = "0070_agent_env"
down_revision = "0061_parity_merge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_environment",
        sa.Column("uid", sa.String(), sa.ForeignKey("user.uid", ondelete="CASCADE"), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("variables", sa.JSON(), nullable=False),
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_table("agent_environment")
