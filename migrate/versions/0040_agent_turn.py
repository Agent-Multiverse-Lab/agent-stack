"""新增会话内的 Agent Turn 及跨会话委派关系，保留未分组的历史 Run。"""

import sqlite3
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import op

revision = "0040_agent_turn"
down_revision = "0039_agent_session"
branch_labels = None
depends_on = None


@contextmanager
def _alter_agent_run():
    # SQLite 添加复合外键需要重建表。仅在重建期间暂停本连接的外键动作，
    # 避免 DROP 旧表时级联删除 Execution 或清空消息的 run_id。
    db = op.get_bind().connection.driver_connection if op.get_context().dialect.name == "sqlite" else None
    enabled = db is not None and db.getconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_FKEY)
    if db is not None and enabled:
        db.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_FKEY, False)
    try:
        with op.batch_alter_table("agent_run") as batch:
            yield batch
    finally:
        if db is not None and enabled:
            db.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_FKEY, True)
    if db is not None and enabled and db.execute("PRAGMA foreign_key_check").fetchone():
        raise RuntimeError("重建 agent_run 后外键检查失败")


def upgrade() -> None:
    op.create_table(
        "agent_turn",
        sa.Column("id", sa.String(64), primary_key=True, comment="轮次ID"),
        sa.Column(
            "agent_session_id",
            sa.Integer(),
            sa.ForeignKey("agent_session.id", name="fk_agent_turn_session", ondelete="CASCADE"),
            nullable=False,
            comment="所属会话ID",
        ),
        sa.Column(
            "parent_turn_id",
            sa.String(64),
            sa.ForeignKey("agent_turn.id", name="fk_agent_turn_parent"),
            nullable=True,
            comment="直接委派本轮的 Turn ID，独立任务为空",
        ),
        sa.Column("status", sa.String(32), nullable=False, server_default="running", comment="整轮任务状态"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now(), comment="创建时间"),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True, comment="结束时间"),
        sa.UniqueConstraint("id", "agent_session_id", name="uq_agent_turn_id_session"),
        sa.CheckConstraint("parent_turn_id <> id", name="ck_agent_turn_not_self"),
        sa.CheckConstraint(
            "(status IN ('running', 'waiting', 'cancel_requested') AND finished_at IS NULL) OR (status IN ('completed', 'failed', 'cancelled') AND finished_at IS NOT NULL)",
            name="ck_agent_turn_status_finished",
        ),
        sa.CheckConstraint("finished_at >= created_at", name="ck_agent_turn_time_order"),
    )
    op.create_index("ix_agent_turn_parent", "agent_turn", ["parent_turn_id"])
    op.create_index(
        "uq_agent_turn_one_open_per_session",
        "agent_turn",
        ["agent_session_id"],
        unique=True,
        postgresql_where=sa.text("finished_at IS NULL"),
        sqlite_where=sa.text("finished_at IS NULL"),
    )
    op.create_index(
        "ix_agent_turn_session_history",
        "agent_turn",
        ["agent_session_id", sa.text("created_at DESC"), sa.text("id DESC")],
    )
    with _alter_agent_run() as batch:
        batch.add_column(sa.Column("turn_id", sa.String(64), nullable=True, comment="所属轮次ID"))
        batch.create_foreign_key(
            "fk_agent_run_turn", "agent_turn", ["turn_id", "agent_session_id"], ["id", "agent_session_id"]
        )
    op.create_index("ix_agent_run_turn_status", "agent_run", ["turn_id", "agent_status"])


def downgrade() -> None:
    op.drop_index("ix_agent_run_turn_status", table_name="agent_run")
    with _alter_agent_run() as batch:
        batch.drop_constraint("fk_agent_run_turn", type_="foreignkey")
        batch.drop_column("turn_id")
    op.drop_table("agent_turn")
