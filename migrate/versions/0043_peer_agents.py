"""Use visibility for public entry points and session edges for collaboration."""

import sqlalchemy as sa
from alembic import op

revision = "0043_peer_agents"
down_revision = "0042_session_skills"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.rename_table("subagent_session_relation", "agent_session_relation")
    # 保留已有角色值供降级使用。新记录只需要 internal_only 和执行图配置。
    op.alter_column("agent", "role", new_column_name="legacy_role", nullable=True)
    op.alter_column("agent", "is_subagent", new_column_name="legacy_is_subagent", nullable=True, server_default=None)


def downgrade() -> None:
    op.rename_table("agent_session_relation", "subagent_session_relation")
    # 直接由当前 ORM 新建的库没有历史列。
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("agent")}
    if "legacy_is_subagent" not in columns:
        op.add_column("agent", sa.Column("legacy_is_subagent", sa.Boolean()))
    if "legacy_role" not in columns:
        op.add_column("agent", sa.Column("legacy_role", sa.String(32)))
    op.execute("UPDATE agent SET legacy_is_subagent = (backend_id = 'SubAgentGraph') WHERE legacy_is_subagent IS NULL")
    op.execute("UPDATE agent SET legacy_role = CASE WHEN legacy_is_subagent THEN 'subagent' ELSE 'orchestrator' END WHERE legacy_role IS NULL")
    op.alter_column("agent", "legacy_role", new_column_name="role", nullable=False)
    op.alter_column("agent", "legacy_is_subagent", new_column_name="is_subagent", nullable=False, server_default=sa.false())
