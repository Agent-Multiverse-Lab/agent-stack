"""统一会话表及其引用的命名，保留已有 ID、消息和 Run。"""

import sqlalchemy as sa
from alembic import op

revision = "0039_agent_session"
down_revision = "0038_model_provider_api_key_env"
branch_labels = None
depends_on = None


def _rename(source: str, target: str, old_relation: str, relation: str) -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if {target, relation} & tables:
        # 新库可能已由 ORM 初始化。混合版本不能靠猜测哪张表有数据来处理。
        if {target, relation} <= tables and not {source, old_relation} & tables:
            return
        raise RuntimeError("会话表命名冲突，请先核对数据库版本和会话数据")

    op.rename_table(source, target)
    op.rename_table(old_relation, relation)
    for table, prefix, suffix in (
        (target, "", "_metadata"),
        ("message", "", "_id"),
        ("agent_run", "", "_id"),
        (relation, "parent_", "_id"),
        (relation, "child_", "_id"),
    ):
        op.alter_column(table, f"{prefix}{source}{suffix}", new_column_name=f"{prefix}{target}{suffix}")

    def renamed(name: str) -> str:
        return name.replace(old_relation, relation).replace(source, target)

    if bind.dialect.name == "sqlite":
        # SQLite 原地改表和列后会更新约束表达式，但保留约束名。
        with op.batch_alter_table(relation) as batch:
            batch.drop_constraint(f"ck_{old_relation}_not_self", type_="check")
            batch.create_check_constraint(f"ck_{relation}_not_self", f"parent_{target}_id <> child_{target}_id")

    inspector = sa.inspect(bind)
    quote = bind.dialect.identifier_preparer.quote
    for table in (target, relation, "message", "agent_run"):
        if bind.dialect.name == "postgresql":
            # 旧迁移显式命名的外键和 ORM 自建库的默认名称不同，按实际名称改名。
            constraints = [
                inspector.get_pk_constraint(table),
                *inspector.get_foreign_keys(table),
                *inspector.get_check_constraints(table),
                *inspector.get_unique_constraints(table),
            ]
            for constraint in constraints:
                name = constraint["name"]
                if name and renamed(name) != name:
                    op.execute(f"ALTER TABLE {table} RENAME CONSTRAINT {quote(name)} TO {quote(renamed(name))}")

        for index in inspector.get_indexes(table):
            name = index["name"]
            if index.get("duplicates_constraint") or not name or renamed(name) == name:
                continue
            if bind.dialect.name == "sqlite":
                op.drop_index(name, table_name=table)
                op.create_index(
                    renamed(name),
                    table,
                    index["column_names"],
                    unique=index["unique"],
                    **index.get("dialect_options", {}),
                )
            else:
                op.execute(f"ALTER INDEX {quote(name)} RENAME TO {quote(renamed(name))}")

    if bind.dialect.name == "postgresql":
        for old, new in ((source, target), (old_relation, relation)):
            op.execute(f"ALTER SEQUENCE IF EXISTS {old}_id_seq RENAME TO {new}_id_seq")


def upgrade() -> None:
    _rename("conversation", "agent_session", "subagent_conversation_relation", "subagent_session_relation")


def downgrade() -> None:
    _rename("agent_session", "conversation", "subagent_session_relation", "subagent_conversation_relation")
