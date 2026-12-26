"""按活跃会话树补齐隐式项目。保留会话目录、归档状态与历史排序。"""

from uuid import uuid4

import sqlalchemy as sa
from alembic import op

revision = "0058_implicit_projects"
down_revision = "0057_workspace_binding"
branch_labels = None
depends_on = None


def upgrade() -> None:
    db = op.get_bind()
    if db.dialect.name == "postgresql":
        db.execute(sa.text("LOCK TABLE agent_session IN SHARE ROW EXCLUSIVE MODE"))
    op.add_column("project", sa.Column("selection_status", sa.String(16), nullable=False, server_default="selectable"))

    # 旧会话没有独立目录时保留 NULL，继续使用原个人工作区。协作成员沿用根项目。
    rows = db.execute(sa.text("""
        SELECT s.id, s.uid, COALESCE(s.tree_root_thread_id, s.thread_id) AS root_id,
               r.project_id, COALESCE(r.workdir_path, s.workdir_path) AS workdir
        FROM agent_session AS s LEFT JOIN agent_session AS r
          ON r.uid = s.uid AND r.thread_id = COALESCE(s.tree_root_thread_id, s.thread_id)
         AND r.deleted_at IS NULL
        WHERE s.deleted_at IS NULL AND s.project_id IS NULL
        ORDER BY s.id
    """))
    projects = {}
    changes = []
    for row in rows:
        key = (row.uid, row.root_id)
        if not row.project_id and key not in projects:
            projects[key] = {"uid": row.uid, "project": str(uuid4()), "path": row.workdir}
        changes.append({"id": row.id, "project": row.project_id or projects[key]["project"]})
    if projects:
        db.execute(sa.text("""
            INSERT INTO project (uid, project_id, name, selection_status, managed, workdir_path)
            VALUES (:uid, :project, '', 'implicit', TRUE, :path)
        """), list(projects.values()))
    if changes:
        db.execute(sa.text("UPDATE agent_session SET project_id = :project WHERE id = :id"), changes)


def downgrade() -> None:
    db = op.get_bind()
    db.execute(sa.text("""
        UPDATE agent_session SET project_id = NULL
        WHERE project_id IN (SELECT project_id FROM project WHERE selection_status = 'implicit')
    """))
    db.execute(sa.text("DELETE FROM project WHERE selection_status = 'implicit'"))
    op.drop_column("project", "selection_status")
