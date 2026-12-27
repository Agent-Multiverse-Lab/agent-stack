"""个人长期记忆与用户开关，未保存的账户沿用启用且内容为空的默认值。"""

import sqlalchemy as sa
from alembic import op

revision = "0078_user_memory"
down_revision = "0061_parity_merge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_memory",
        sa.Column("uid", sa.String(), sa.ForeignKey("user.uid", ondelete="CASCADE"), primary_key=True),
        sa.Column("enable_memory", sa.Boolean(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        if_not_exists=True,
    )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT 1 FROM user_memory LIMIT 1")):
        raise RuntimeError("请先备份并移除个人记忆及开关记录，再执行降级")
    op.drop_table("user_memory")
