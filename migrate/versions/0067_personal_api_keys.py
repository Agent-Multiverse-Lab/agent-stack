"""个人 API 密钥，保留已撤销密钥的创建请求标识。"""

import sqlalchemy as sa
from alembic import op

revision = "0067_personal_api_keys"
down_revision = "0061_parity_merge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "personal_api_key",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("uid", sa.String(), sa.ForeignKey("user.uid", ondelete="CASCADE"), nullable=False),
        sa.Column("request_id", sa.String(36), nullable=False),
        sa.Column("password_version", sa.String(64), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("key_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("key_prefix", sa.String(12), nullable=False),
        sa.Column("access_level", sa.String(16), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("last_used_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("uid", "request_id", name="uq_personal_api_key_request"),
        sa.CheckConstraint("access_level IN ('agents', 'knowledge')", name="ck_personal_api_key_access"),
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_table("personal_api_key")
