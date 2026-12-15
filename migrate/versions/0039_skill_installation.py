"""给已有 Skill 补充修订、来源、授权、Agent 关联及有期限的安装草稿。"""

from uuid import uuid4

import sqlalchemy as sa
from alembic import op

revision = "0039_skill_installation"
down_revision = "0038_model_provider_api_key_env"
branch_labels = None
depends_on = None


def upgrade():
    db = op.get_bind()
    # 0038 及以前的 skill 仅由 ORM 建表，未启动过旧版服务的库可能没有这张表。
    if not sa.inspect(db).has_table("skill"):
        op.create_table(
            "skill",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("uid", sa.String(64), sa.ForeignKey("user.uid", ondelete="SET NULL")),
            sa.Column("slug", sa.String(128), nullable=False),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("skill_type", sa.String(32), nullable=False),
            sa.Column("description", sa.Text(), nullable=False),
            sa.Column("instruction", sa.Text(), nullable=False),
            sa.Column("skill_assets", sa.JSON(), nullable=False),
            sa.Column("visibility", sa.String(16), nullable=False),
            sa.Column("enabled", sa.Boolean(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("created_by", sa.String(64)),
            sa.Column("updated_by", sa.String(64)),
        )
        op.create_index("ix_skill_slug", "skill", ["slug"], unique=True)
    columns = {c["name"] for c in sa.inspect(db).get_columns("skill")}
    for column in (
        sa.Column("source_type", sa.String(32), nullable=False, server_default="upload"),
        sa.Column("version", sa.String(64)),
        sa.Column("content_hash", sa.String(64)),
        sa.Column("share_config", sa.JSON(), nullable=False, server_default="{}"),
    ):
        if column.name not in columns:
            op.add_column("skill", column)
    if "revision" not in columns:
        op.add_column("skill", sa.Column("revision", sa.String(32), nullable=False, server_default=""))
        skill = sa.table("skill", sa.column("id"), sa.column("revision"))
        for skill_id in db.scalars(sa.select(skill.c.id)):
            db.execute(skill.update().where(skill.c.id == skill_id).values(revision=uuid4().hex))
        if db.dialect.name != "sqlite":
            op.alter_column("skill", "revision", server_default=None)
    # API 或 Worker 的 create_all 可能先于迁移完成。
    op.create_table(
        "skill_agent",
        sa.Column("skill_id", sa.Integer(), sa.ForeignKey("skill.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("agent_id", sa.Integer(), sa.ForeignKey("agent.id", ondelete="CASCADE"), primary_key=True),
        if_not_exists=True,
    )
    op.create_index("ix_skill_agent_agent_id", "skill_agent", ["agent_id"], if_not_exists=True)
    op.create_table(
        "skill_install_draft",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("uid", sa.String(64), sa.ForeignKey("user.uid", ondelete="CASCADE"), nullable=False),
        sa.Column("instruction", sa.Text(), nullable=False),
        sa.Column("skill_assets", sa.JSON(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        if_not_exists=True,
    )
    for column in ("uid", "expires_at"):
        op.create_index(f"ix_skill_install_draft_{column}", "skill_install_draft", [column], if_not_exists=True)


def downgrade():
    op.drop_table("skill_install_draft")
    op.drop_table("skill_agent")
    for column in ("revision", "share_config", "content_hash", "version", "source_type"):
        op.drop_column("skill", column)
