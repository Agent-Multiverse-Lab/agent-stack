"""为新部署建立不可为空的项目工作目录和会话归属。"""

import sqlalchemy as sa
from alembic import op

revision = "0045_project_workdir"
down_revision = "0044_session_tasks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    for table in ("project", "agent_session"):
        if connection.scalar(sa.select(sa.literal(1)).select_from(sa.table(table)).limit(1)):
            raise RuntimeError("项目工作目录需要空项目库和会话库，请使用新数据库部署，不会自动转换或删除旧数据")

    old_keys = sa.inspect(connection).get_foreign_keys("agent_session")
    with op.batch_alter_table("project") as batch:
        batch.add_column(sa.Column("workdir_path", sa.String(1024), nullable=False))
        batch.add_column(sa.Column("directory_mode", sa.String(16), nullable=False))
        batch.add_column(sa.Column("request_id", sa.String(128)))
        batch.create_unique_constraint("uq_project_owner", ["uid", "project_id"])
        batch.create_unique_constraint("uq_project_request", ["uid", "request_id"])
        batch.create_check_constraint("ck_project_directory_mode", "directory_mode IN ('linked', 'managed')")
    with op.batch_alter_table("agent_session") as batch:
        for key in old_keys:
            if key["constrained_columns"] == ["project_id"]:
                batch.drop_constraint(key["name"], type_="foreignkey")
        batch.add_column(sa.Column("creation_digest", sa.String(64)))
        batch.alter_column("project_id", existing_type=sa.String(64), nullable=False)
        batch.create_foreign_key("fk_session_project_owner", "project", ["uid", "project_id"], ["uid", "project_id"])


def downgrade() -> None:
    with op.batch_alter_table("agent_session") as batch:
        batch.drop_constraint("fk_session_project_owner", type_="foreignkey")
        batch.alter_column("project_id", existing_type=sa.String(64), nullable=True)
        batch.create_foreign_key("fk_agent_session_project", "project", ["project_id"], ["project_id"], ondelete="SET NULL")
        batch.drop_column("creation_digest")
    with op.batch_alter_table("project") as batch:
        batch.drop_constraint("ck_project_directory_mode", type_="check")
        batch.drop_constraint("uq_project_request", type_="unique")
        batch.drop_constraint("uq_project_owner", type_="unique")
        batch.drop_column("request_id")
        batch.drop_column("directory_mode")
        batch.drop_column("workdir_path")
