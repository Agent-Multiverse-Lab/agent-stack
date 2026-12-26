"""知识库暂存、回执、分块和评估数据集。"""

import sqlalchemy as sa
from alembic import op

revision = "0045_knowledge_workbench"
down_revision = "0044_session_tasks"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "knowledge_identity",
        sa.Column("uid", sa.String(128), sa.ForeignKey("user.uid", ondelete="CASCADE"), primary_key=True),
        sa.Column("role", sa.String(16), nullable=False, server_default="user"),
        sa.Column("department_id", sa.Integer),
        sa.CheckConstraint("role IN ('user', 'admin', 'superadmin')", name="ck_knowledge_role"),
    )
    op.add_column("knowledge_file", sa.Column("processing_params", sa.JSON(), nullable=False, server_default="{}"))
    op.add_column("knowledge_file", sa.Column("content_hash", sa.String(64)))
    op.create_table(
        "knowledge_stage",
        sa.Column("stage_id", sa.String(32), primary_key=True),
        sa.Column("kb_id", sa.String(128), sa.ForeignKey("knowledge_base.kb_id", ondelete="CASCADE"), nullable=True, index=True),
        sa.Column("uid", sa.String(128), nullable=False),
        sa.Column("filename", sa.String(512), nullable=False),
        sa.Column("content_type", sa.String(128), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("object_name", sa.String(1024), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False, index=True),
    )
    op.create_table(
        "knowledge_import",
        sa.Column("uid", sa.String(128), primary_key=True),
        sa.Column("import_id", sa.String(128), primary_key=True),
        sa.Column("kb_id", sa.String(128), sa.ForeignKey("knowledge_base.kb_id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("response", sa.JSON, nullable=False),
    )
    op.create_table(
        "knowledge_chunk",
        sa.Column("chunk_id", sa.String(100), primary_key=True),
        sa.Column("file_id", sa.String(64), sa.ForeignKey("knowledge_file.file_id", ondelete="CASCADE"), nullable=False),
        sa.Column("kb_id", sa.String(128), sa.ForeignKey("knowledge_base.kb_id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("generation", sa.String(64), nullable=False),
        sa.Column("chunk_index", sa.Integer, nullable=False),
        sa.Column("content", sa.Text, nullable=False),
        sa.Column("location", sa.JSON, nullable=False),
        sa.Column("extraction", sa.JSON),
        sa.Column("extraction_error", sa.Text),
        sa.UniqueConstraint("file_id", "chunk_index", name="uq_knowledge_chunk_order"),
    )
    op.create_table(
        "knowledge_dataset",
        sa.Column("dataset_id", sa.String(32), primary_key=True),
        sa.Column("kb_id", sa.String(128), sa.ForeignKey("knowledge_base.kb_id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("items", sa.JSON, nullable=False),
        sa.Column("generation_params", sa.JSON),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade():
    tables = ("knowledge_identity", "knowledge_dataset", "knowledge_chunk", "knowledge_import", "knowledge_stage")
    for table in tables:
        if op.get_bind().execute(sa.text(f"SELECT 1 FROM {table} LIMIT 1")).first():
            raise RuntimeError("工作台已有数据，请先备份并迁出后再回退")
    if op.get_bind().execute(sa.text("SELECT 1 FROM knowledge_file WHERE content_hash IS NOT NULL OR CAST(processing_params AS text) <> '{}' LIMIT 1")).first():
        raise RuntimeError("文件已有处理参数或摘要，回退会丢失数据")
    for table in tables:
        op.drop_table(table)
    op.drop_column("knowledge_file", "content_hash")
    op.drop_column("knowledge_file", "processing_params")
