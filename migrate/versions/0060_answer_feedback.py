"""每条最终回答保留一份可撤销的用户反馈。"""

import sqlalchemy as sa
from alembic import op

revision = "0060_answer_feedback"
down_revision = "0058_implicit_projects"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "answer_feedback",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("message_id", sa.Integer(), sa.ForeignKey("message.id", ondelete="CASCADE"), nullable=False),
        sa.Column("rating", sa.String(7), nullable=False),
        sa.Column("reason", sa.String(2000), nullable=False),
        sa.UniqueConstraint("message_id", name="uq_answer_feedback_message"),
        sa.CheckConstraint("rating IN ('like', 'dislike')", name="ck_answer_feedback_rating"),
        sa.CheckConstraint("length(reason) <= 2000", name="ck_answer_feedback_reason"),
        if_not_exists=True,
    )
    op.create_index("ix_answer_feedback_rating_id", "answer_feedback", ["rating", "id"], if_not_exists=True)


def downgrade() -> None:
    op.drop_table("answer_feedback")
