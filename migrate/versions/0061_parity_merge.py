"""合并技能版本、定时任务和回答反馈三个独立迁移。"""

revision = "0061_parity_merge"
down_revision = ("0058_skill_versions", "0059_schedule_management", "0060_answer_feedback")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
