"""创建协作事件表，保留每次投递与轮次状态。"""

import sqlalchemy as sa
from alembic import op

revision = "0049_cooperation_events"
down_revision = "0048_cooperation_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cooperation_event",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer, "sqlite"), primary_key=True, autoincrement=True),
        sa.Column("uid", sa.String(64), nullable=False),
        sa.Column("sender_thread_id", sa.String(64), nullable=False),
        sa.Column("recipient_thread_id", sa.String(64)),
        sa.Column("turn_id", sa.String(64), nullable=False),
        sa.Column("run_id", sa.String(64), nullable=False),
        sa.Column("event_key", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("content", sa.Text),
        sa.Column("status", sa.String(32)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("uid", "sender_thread_id", "event_key", name="uq_cooperation_event_sender_key"),
        sa.CheckConstraint(
            "(kind = 'message' AND recipient_thread_id IS NOT NULL AND content IS NOT NULL AND status IS NULL) OR "
            "(kind = 'turn_status' AND recipient_thread_id IS NULL AND content IS NULL AND status IS NOT NULL)",
            name="ck_cooperation_event_payload",
        ),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_cooperation_event_recipient", "cooperation_event", ["uid", "recipient_thread_id", "id"])
    op.create_index("ix_cooperation_event_sender", "cooperation_event", ["uid", "sender_thread_id", "id"])


def downgrade() -> None:
    op.drop_table("cooperation_event")
