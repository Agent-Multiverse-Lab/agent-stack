"""隔离文档处理、索引发布和外部清理。"""

import sqlalchemy as sa
from alembic import op

revision = "0040_knowledge_publication"
down_revision = "0039_task_service_schedules"
branch_labels = None
depends_on = None

_NAMES = {
    "knowledge_base": ("uq_knowledge_base_owner_name", ["uid", "name"]),
    "knowledge_folder": ("uq_knowledge_folder_sibling", ["kb_id", "coalesce(parent_id, '')", "name"]),
    "knowledge_file": ("uq_knowledge_file_sibling", ["kb_id", "coalesce(folder_id, '')", "original_file_name"]),
}


def upgrade():
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    # 旧版允许同名文件，不静默改名或丢弃已有文档。
    for table, (index, columns) in _NAMES.items():
        if any(item["name"] == index for item in inspector.get_indexes(table)):
            continue
        group_by = ", ".join(columns)
        if conn.scalar(sa.text(f"SELECT 1 FROM {table} GROUP BY {group_by} HAVING count(*) > 1 LIMIT 1")):
            raise RuntimeError(f"{table} 存在同名记录，请先按 {group_by} 检查并改名后重试迁移")
        op.create_index(index, table, [sa.text(c) if "(" in c else c for c in columns], unique=True)

    existing = {item["name"] for item in inspector.get_columns("knowledge_file")}
    for column in (
        sa.Column("markdown_revision", sa.Integer, nullable=False, server_default="0"),
        sa.Column("processing_task_id", sa.String(64)),
        sa.Column("index_generation", sa.String(32)),
    ):
        if column.name not in existing:
            op.add_column("knowledge_file", column)
    op.execute(
        "UPDATE knowledge_file SET markdown_revision = 1 WHERE markdown_object_name IS NOT NULL AND markdown_revision = 0"
    )
    if not inspector.has_table("knowledge_cleanup"):
        op.create_table(
            "knowledge_cleanup",
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column("kind", sa.String(32), nullable=False),
            sa.Column("payload", sa.JSON, nullable=False),
            sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
            sa.Column("available_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("last_error", sa.Text),
            sa.Column("wait_for_token", sa.String(32)),
        )
        op.create_index("ix_knowledge_cleanup_available_at", "knowledge_cleanup", ["available_at"])


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT 1 FROM knowledge_cleanup LIMIT 1")):
        raise RuntimeError("请先等待外部清理任务执行完成")
    if op.get_bind().scalar(sa.text("SELECT 1 FROM knowledge_file WHERE index_generation IS NOT NULL LIMIT 1")):
        raise RuntimeError("旧版本无法读取带代次的索引，请先清理相关索引再回退")
    op.drop_table("knowledge_cleanup")
    for column in ("index_generation", "processing_task_id", "markdown_revision"):
        op.drop_column("knowledge_file", column)
    for table, (index, _) in _NAMES.items():
        op.drop_index(index, table_name=table)
