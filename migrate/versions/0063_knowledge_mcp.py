"""单库只读 MCP 密钥，删除库或签发者时一并撤销。"""

import sqlalchemy as sa
from alembic import op

revision = "0063_knowledge_mcp"
down_revision = "0061_parity_merge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "knowledge_mcp_key",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("kb_id", sa.String(128), sa.ForeignKey("knowledge_base.kb_id", ondelete="CASCADE"), nullable=False),
        sa.Column("uid", sa.String(128), sa.ForeignKey("user.uid", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("prefix", sa.String(16), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        if_not_exists=True,
    )
    op.create_index("ix_knowledge_mcp_key_kb_id", "knowledge_mcp_key", ["kb_id"], if_not_exists=True)


def downgrade() -> None:
    op.drop_table("knowledge_mcp_key")
