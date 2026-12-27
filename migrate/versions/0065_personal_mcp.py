"""增加按用户隔离的 MCP 服务和连接。"""

import sqlalchemy as sa
from alembic import op

revision = "0065_personal_mcp"
down_revision = "0061_parity_merge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("personal_mcp"):
        return
    op.create_table(
        "personal_mcp",
        sa.Column("uid", sa.String(), sa.ForeignKey("user.uid", ondelete="CASCADE"), primary_key=True),
        sa.Column("slug", sa.String(20), primary_key=True),
        sa.Column("revision", sa.String(32), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("encrypted", sa.Text(), nullable=False),
        sa.Column("credential_set", sa.Boolean(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True)),
        sa.Column("tools", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT 1 FROM personal_mcp LIMIT 1")):
        raise RuntimeError("请先备份并清空个人 MCP 服务后再降级")
    op.drop_table("personal_mcp")
