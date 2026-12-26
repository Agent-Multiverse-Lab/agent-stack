"""登记 Docker 沙箱及其尚未结束的命令。"""

import sqlalchemy as sa
from alembic import op

revision = "0055_docker_sandbox"
down_revision = "0054_cooperation_settings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "docker_sandbox",
        sa.Column("run_id", sa.String(64), primary_key=True),
        sa.Column("generation", sa.String(32), nullable=False, unique=True),
        sa.Column("container_id", sa.String(64), nullable=False, unique=True),
        sa.Column("owner", sa.String(128), nullable=False),
        sa.Column("command_id", sa.String(32)),
        sa.Column("deadline", sa.DateTime(timezone=True)),
        sa.Column("cleanup_requested", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.CheckConstraint("(command_id IS NULL) = (deadline IS NULL)", name="ck_docker_sandbox_deadline"),
        if_not_exists=True,
    )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM docker_sandbox")):
        raise RuntimeError("请先等待 Docker 沙箱全部回收，再降级")
    op.drop_table("docker_sandbox")
