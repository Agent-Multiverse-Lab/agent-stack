"""网页工具按操作选择供应商，密钥只保存密文。"""

import sqlalchemy as sa
from alembic import op

revision = "0073_web_search_settings"
down_revision = "0061_parity_merge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "web_search_settings",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("search", sa.String(16)),
        sa.Column("fetch", sa.String(16)),
        sa.Column("tavily_ciphertext", sa.Text()),
        sa.Column("deepseek_ciphertext", sa.Text()),
        sa.Column("doubao_ciphertext", sa.Text()),
        sa.CheckConstraint("id = 1", name="ck_web_search_singleton"),
        sa.CheckConstraint("search IN ('tavily', 'deepseek', 'doubao')", name="ck_web_search_provider"),
        sa.CheckConstraint("\"fetch\" IN ('tavily', 'deepseek')", name="ck_web_fetch_provider"),
        if_not_exists=True,
    )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text(
        'SELECT 1 FROM web_search_settings WHERE search IS NOT NULL OR "fetch" IS NOT NULL '
        "OR tavily_ciphertext IS NOT NULL OR deepseek_ciphertext IS NOT NULL OR doubao_ciphertext IS NOT NULL LIMIT 1"
    )):
        raise RuntimeError("请先备份网页服务配置，清除已保存的 API Key 并将搜索和抓取恢复为自动选择")
    op.drop_table("web_search_settings")
