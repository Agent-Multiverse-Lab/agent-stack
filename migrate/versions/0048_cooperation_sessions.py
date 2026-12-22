"""保存协作会话的根、路径与配置快照，沿现有关系回填历史分支。"""

import sqlalchemy as sa
from alembic import op

revision = "0048_cooperation_sessions"
down_revision = "0047_agent_input_receipt"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_session", sa.Column("tree_root_thread_id", sa.String(64)))
    op.add_column("agent_session", sa.Column("cooperation_name", sa.String(64)))
    op.add_column("agent_session", sa.Column("cooperation_path", sa.String(1024)))
    op.add_column("agent_session", sa.Column("config_snapshot", sa.JSON(none_as_null=True)))
    # 存量子会话没有固定名称，按内部主键命名，避免相同标题碰撞。失联或跨用户关系不参与回填。
    op.execute("""
        WITH RECURSIVE members(id, uid, root_id, name, path, project_id) AS (
            SELECT s.id, s.uid, s.thread_id, 'root', '/root', s.project_id
            FROM agent_session s WHERE s.deleted_at IS NULL AND NOT EXISTS (
                SELECT 1 FROM agent_session_relation r
                WHERE r.child_agent_session_id=s.id AND r.deleted_at IS NULL
            )
            UNION ALL
            SELECT c.id, c.uid, m.root_id, 'child-' || c.id, m.path || '/child-' || c.id, m.project_id
            FROM members m JOIN agent_session_relation r ON r.parent_agent_session_id=m.id
            JOIN agent_session c ON c.id=r.child_agent_session_id
            WHERE c.uid=m.uid AND r.uid=m.uid AND r.deleted_at IS NULL AND c.deleted_at IS NULL
        )
        UPDATE agent_session SET tree_root_thread_id=m.root_id, cooperation_name=m.name,
            cooperation_path=m.path, project_id=m.project_id
        FROM members m WHERE agent_session.id=m.id
    """)
    op.create_index(
        "uq_agent_session_tree_path", "agent_session", ["uid", "tree_root_thread_id", "cooperation_path"],
        unique=True, postgresql_where=sa.text("deleted_at IS NULL"), sqlite_where=sa.text("deleted_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_agent_session_tree_path", table_name="agent_session")
    for name in ("config_snapshot", "cooperation_path", "cooperation_name", "tree_root_thread_id"):
        op.drop_column("agent_session", name)
