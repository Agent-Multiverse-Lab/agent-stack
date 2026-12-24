"""为现有协作树保留默认可运行状态。"""

import sqlalchemy as sa
from alembic import op

revision = "0050_cooperation_runtime"
down_revision = "0049_cooperation_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_session", sa.Column("cooperation_stopped", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("agent_session", "cooperation_stopped")
