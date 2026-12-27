"""应用接入与非登录终端身份。"""

import sqlalchemy as sa
from alembic import op

revision = "0066_api_apps"
down_revision = "0061_parity_merge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("user", sa.Column("is_app_user", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table(
        "api_application",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("owner_uid", sa.String(64), sa.ForeignKey("user.uid"), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("agent_id", sa.String(64), nullable=False),
        sa.Column("model_spec", sa.String(256), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("owner_uid", "name", name="uq_api_application_owner_name"),
    )
    op.create_table(
        "api_app_key",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("app_id", sa.String(32), sa.ForeignKey("api_application.id"), nullable=False, index=True),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False, unique=True),
        sa.Column("suffix", sa.String(6), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "api_app_user",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("app_id", sa.String(32), sa.ForeignKey("api_application.id"), nullable=False),
        sa.Column("external_id", sa.String(128), nullable=False),
        sa.Column("uid", sa.String(64), sa.ForeignKey("user.uid"), nullable=False, unique=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("app_id", "external_id", name="uq_api_app_user_external"),
    )


def downgrade() -> None:
    # 影子用户及历史会话保留，登录状态仍为停用。
    op.drop_table("api_app_user")
    op.drop_table("api_app_key")
    op.drop_table("api_application")
    op.drop_column("user", "is_app_user")
