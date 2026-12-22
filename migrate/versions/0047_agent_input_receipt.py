"""输入和控制命令的幂等回执。"""

import sqlalchemy as sa
from alembic import op

revision = "0047_agent_input_receipt"
down_revision = "0046_turn_lifecycle"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_input_receipt",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("uid", sa.String(64), nullable=False),
        sa.Column("thread_id", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("intent_hash", sa.String(64), nullable=False),
        sa.Column("input_id", sa.String(128)),
        sa.Column("turn_id", sa.String(64)),
        sa.Column("run_id", sa.String(64)),
        sa.Column("response", sa.JSON(none_as_null=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("uid", "thread_id", "idempotency_key", name="uq_agent_input_receipt_scope"),
    )


def downgrade() -> None:
    op.drop_table("agent_input_receipt")
