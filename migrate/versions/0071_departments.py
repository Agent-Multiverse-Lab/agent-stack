"""为知识身份及共享范围内的历史部门编号建立目录。"""

import sqlalchemy as sa
from alembic import op

revision = "0071_departments"
down_revision = "0061_parity_merge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    departments = op.create_table(
        "department",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("name", sa.String(50), unique=True, nullable=False),
        sa.Column("description", sa.String(255), nullable=False, server_default=""),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    db = op.get_bind()
    op.bulk_insert(departments, _legacy_rows(db))
    db.execute(sa.text("SELECT setval(pg_get_serial_sequence('department', 'id'), max(id)) FROM department"))
    op.create_foreign_key(
        "fk_knowledge_identity_department", "knowledge_identity", "department",
        ["department_id"], ["id"], ondelete="RESTRICT",
    )
    op.create_index("ix_knowledge_identity_department_id", "knowledge_identity", ["department_id"])
    op.add_column("knowledge_identity", sa.Column(
        "is_department_admin", sa.Boolean, nullable=False, server_default=sa.false(),
    ))
    op.create_check_constraint(
        "ck_department_admin", "knowledge_identity", "NOT is_department_admin OR department_id IS NOT NULL",
    )


def _legacy_rows(db) -> list[dict]:
    """仅提取历史共享范围，避免加载连接设置。"""
    assigned = set(db.scalars(sa.text(
        "SELECT DISTINCT department_id FROM knowledge_identity WHERE department_id IS NOT NULL"
    )))
    referenced = set()
    # 仅共享配置中出现的编号也要占位，避免新部门继承同编号的旧授权。
    bases = sa.table("knowledge_base", sa.column("settings", sa.JSON()))
    for share in db.scalars(sa.select(bases.c.settings["_share"])):
        if not isinstance(share, dict):
            continue
        for key in ("read_scope", "manage_scope"):
            scope = share.get(key)
            if isinstance(scope, dict) and scope.get("access_level") == "department":
                referenced.update(int(value) for value in scope["department_ids"])
    ids = assigned | referenced | {1}
    if min(ids) < 1 or max(ids) >= 2_147_483_647:
        raise RuntimeError("请先修正知识身份或共享范围中超出正整数序列范围的部门编号")
    return [
        {
            "id": value,
            "name": "默认部门" if value == 1 else f"迁移部门 {value}",
            "is_active": value in assigned or value not in referenced,
        }
        for value in sorted(ids)
    ]


def downgrade() -> None:
    db = op.get_bind()
    if db.scalar(sa.text(
        "SELECT EXISTS (SELECT 1 FROM department WHERE NOT is_active) "
        "OR EXISTS (SELECT 1 FROM knowledge_identity WHERE is_department_admin)"
    )):
        raise RuntimeError("旧版本不支持停用部门和部门管理员，请先核对授权并清理相关状态")
    op.drop_constraint("ck_department_admin", "knowledge_identity", type_="check")
    op.drop_column("knowledge_identity", "is_department_admin")
    op.drop_index("ix_knowledge_identity_department_id", table_name="knowledge_identity")
    op.drop_constraint("fk_knowledge_identity_department", "knowledge_identity", type_="foreignkey")
    op.drop_table("department")
