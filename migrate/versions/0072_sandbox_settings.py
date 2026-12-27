"""个人沙箱偏好与受限的 Cube 操作。"""

import sqlalchemy as sa
from alembic import op

revision = "0072_sandbox_settings"
down_revision = "0061_parity_merge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sandbox_settings",
        sa.Column("uid", sa.String(), sa.ForeignKey("user.uid", ondelete="CASCADE"), primary_key=True),
        sa.Column("execute_seconds", sa.Integer(), nullable=False),
        sa.Column("idle_seconds", sa.Integer()),
        sa.CheckConstraint("execute_seconds > 0", name="ck_sandbox_execute_positive"),
        sa.CheckConstraint("idle_seconds IS NULL OR idle_seconds > execute_seconds + 10", name="ck_sandbox_idle_margin"),
        if_not_exists=True,
    )
    op.create_table(
        "sandbox_operation",
        sa.Column("uid", sa.String(), sa.ForeignKey("user.uid", ondelete="CASCADE"), primary_key=True),
        sa.Column("request_id", sa.String(32), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("generation", sa.String(64)),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("claimed", sa.Boolean(), nullable=False),
        sa.Column("result", sa.JSON()),
        if_not_exists=True,
    )
    op.create_index("ix_sandbox_operation_expires_at", "sandbox_operation", ["expires_at"], if_not_exists=True)


def downgrade() -> None:
    op.drop_table("sandbox_operation")
    op.drop_table("sandbox_settings")
