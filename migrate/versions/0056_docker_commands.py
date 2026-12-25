"""把单命令登记迁移为按容器管理的活动命令集合。"""

import sqlalchemy as sa
from alembic import op

revision = "0056_docker_commands"
down_revision = "0055_docker_sandbox"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 兼容空库由应用先建表再记录 Alembic 版本的部署。
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("docker_command"):
        if "command_id" in {item["name"] for item in inspector.get_columns("docker_sandbox")}:
            raise RuntimeError("Docker 命令登记表与旧字段同时存在，请先核对迁移状态")
        return
    op.create_table(
        "docker_command",
        sa.Column("command_id", sa.String(32), primary_key=True),
        sa.Column("run_id", sa.String(64), sa.ForeignKey("docker_sandbox.run_id", ondelete="CASCADE"), nullable=False),
        sa.Column("deadline", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_index("ix_docker_command_run_id", "docker_command", ["run_id"])
    # 旧命令没有独立进程组监督器。仅对升级时仍有旧命令的容器沿用整容器回收。
    op.execute("UPDATE docker_sandbox SET cleanup_requested = true WHERE command_id IS NOT NULL")
    with op.batch_alter_table("docker_sandbox") as batch:
        batch.drop_constraint("ck_docker_sandbox_deadline", type_="check")
        batch.drop_column("command_id")
        batch.drop_column("deadline")


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM docker_command")):
        raise RuntimeError("请等待 Docker 命令全部结束再降级")
    op.drop_table("docker_command")
    with op.batch_alter_table("docker_sandbox") as batch:
        batch.add_column(sa.Column("command_id", sa.String(32)))
        batch.add_column(sa.Column("deadline", sa.DateTime(timezone=True)))
        batch.create_check_constraint("ck_docker_sandbox_deadline", "(command_id IS NULL) = (deadline IS NULL)")
