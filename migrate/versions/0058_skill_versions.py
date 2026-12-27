"""为已安装的 Skill 保存手动发布的完整包快照。"""

import sqlalchemy as sa
from alembic import op

revision = "0058_skill_versions"
down_revision = "0058_implicit_projects"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "skill_version",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("skill_id", sa.Integer(), sa.ForeignKey("skill.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.String(32), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("instruction", sa.Text(), nullable=False),
        sa.Column("skill_assets", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("skill_id", "version", name="uq_skill_version_version"),
        sa.UniqueConstraint("skill_id", "content_hash", name="uq_skill_version_content_hash"),
        if_not_exists=True,
    )


def downgrade() -> None:
    db = op.get_bind()
    if db.dialect.name == "postgresql":
        db.execute(sa.text("LOCK TABLE skill_version IN ACCESS EXCLUSIVE MODE"))
    if db.scalar(sa.text("SELECT 1 FROM skill_version LIMIT 1")):
        raise RuntimeError("存在技能历史版本，请先备份并清理历史版本后再降级")
    op.drop_table("skill_version")
