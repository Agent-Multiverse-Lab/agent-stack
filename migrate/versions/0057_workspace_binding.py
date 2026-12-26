"""为项目和会话增加可选的工作目录，旧行保留个人根目录。"""

import sqlalchemy as sa
from alembic import op

revision = "0057_workspace_binding"
down_revision = "0056_docker_commands"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("project", sa.Column("managed", sa.Boolean(), nullable=False, server_default=sa.false()))
    for table in ("project", "agent_session"):
        op.add_column(table, sa.Column("workdir_path", sa.String(1024), nullable=True))


def downgrade() -> None:
    for table in ("project", "agent_session"):
        if op.get_bind().scalar(sa.text(f"SELECT 1 FROM {table} WHERE workdir_path IS NOT NULL LIMIT 1")):
            raise RuntimeError("存在工作目录绑定，请先备份并处理绑定后再降级")
    op.drop_column("project", "managed")
    for table in ("agent_session", "project"):
        op.drop_column(table, "workdir_path")
