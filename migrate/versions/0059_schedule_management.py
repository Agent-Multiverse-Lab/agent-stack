"""保留已有计划与触发，补充展示名称、可选创建幂等键和触发来源。"""

import sqlalchemy as sa
from alembic import op

revision = "0059_schedule_management"
down_revision = "0058_implicit_projects"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_schedule", sa.Column("name", sa.String(255)))
    op.add_column("agent_schedule", sa.Column("create_key", sa.String(36)))
    op.add_column("agent_schedule", sa.Column("create_signature", sa.String(64)))
    op.create_index("uq_agent_schedule_create_key", "agent_schedule", ["uid", "create_key"], unique=True)
    op.add_column("agent_schedule_occurrence", sa.Column("trigger", sa.String(16), nullable=False, server_default="scheduled"))


def downgrade() -> None:
    op.drop_column("agent_schedule_occurrence", "trigger")
    op.drop_index("uq_agent_schedule_create_key", table_name="agent_schedule")
    op.drop_column("agent_schedule", "create_signature")
    op.drop_column("agent_schedule", "create_key")
    op.drop_column("agent_schedule", "name")
