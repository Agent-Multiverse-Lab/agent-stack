"""管理员可覆盖协作深度与每棵树的执行上限。"""

import sqlalchemy as sa
from alembic import op

revision = "0054_cooperation_settings"
down_revision = "0053_cooperation_queue_pause"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cooperation_settings",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("max_cooperation_depth", sa.Integer(), nullable=False),
        sa.Column("max_cooperation_concurrency", sa.Integer(), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_cooperation_settings_singleton"),
        sa.CheckConstraint("max_cooperation_depth >= 0", name="ck_cooperation_settings_depth"),
        sa.CheckConstraint("max_cooperation_concurrency >= 1", name="ck_cooperation_settings_concurrency"),
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_table("cooperation_settings")
