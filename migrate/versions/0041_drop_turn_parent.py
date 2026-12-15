"""移除 Turn 自引用，保留会话关系、Run 调用来源及其轮次归属。"""

import sqlite3
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import op

revision = "0041_drop_turn_parent"
down_revision = "0040_agent_turn"
branch_labels = None
depends_on = None


@contextmanager
def _alter_turn():
    # SQLite 需要重建被 agent_run 复合外键引用的表。只在本连接重建期间暂停外键检查。
    db = op.get_bind().connection.driver_connection if op.get_context().dialect.name == "sqlite" else None
    enabled = db is not None and db.getconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_FKEY)
    if db is not None and enabled:
        db.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_FKEY, False)
    try:
        with op.batch_alter_table("agent_turn") as batch:
            yield batch
    finally:
        if db is not None and enabled:
            db.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_FKEY, True)
    if db is not None and enabled and db.execute("PRAGMA foreign_key_check").fetchone():
        raise RuntimeError("重建 agent_turn 后外键检查失败")


def upgrade() -> None:
    op.drop_index("ix_agent_turn_parent", table_name="agent_turn")
    with _alter_turn() as batch:
        batch.drop_constraint("fk_agent_turn_parent", type_="foreignkey")
        batch.drop_constraint("ck_agent_turn_not_self", type_="check")
        batch.drop_column("parent_turn_id")


def downgrade() -> None:
    # 只恢复旧结构，无法从会话关系推断每轮原先指向的父轮次。
    with _alter_turn() as batch:
        batch.add_column(sa.Column("parent_turn_id", sa.String(64), nullable=True, comment="直接委派本轮的 Turn ID，独立任务为空"))
        batch.create_foreign_key("fk_agent_turn_parent", "agent_turn", ["parent_turn_id"], ["id"])
        batch.create_check_constraint("ck_agent_turn_not_self", "parent_turn_id <> id")
    op.create_index("ix_agent_turn_parent", "agent_turn", ["parent_turn_id"])
