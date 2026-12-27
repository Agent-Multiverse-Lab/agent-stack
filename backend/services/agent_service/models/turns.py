"""轮次状态、等待点及执行归属。"""

from uuid import uuid4

from sqlalchemy import JSON, CheckConstraint, Column, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, String, UniqueConstraint, func, text

from backend.infrastructure.database.base import Base


class AgentTurn(Base):
    """一个会话内的一轮任务。会话分支由 AgentSessionRelation 记录。"""

    __tablename__ = "agent_turn"

    id = Column(String(64), primary_key=True, default=lambda: str(uuid4()), comment="轮次ID")
    agent_session_id = Column(
        Integer,
        ForeignKey("agent_session.id", name="fk_agent_turn_session", ondelete="CASCADE"),
        nullable=False,
        comment="所属会话ID",
    )
    status = Column(String(32), nullable=False, server_default="running", comment="整轮任务状态")
    current_run_id = Column(String(64), nullable=True, comment="当前执行段")
    result_run_id = Column(String(64), nullable=True, comment="产生最终回答的执行段")
    waitpoint = Column(JSON(none_as_null=True), nullable=True, comment="当前等待点及其所属 Run")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), comment="创建时间")
    finished_at = Column(DateTime(timezone=True), nullable=True, comment="结束时间")

    __table_args__ = (
        # Run 的复合外键同时校验轮次和会话归属。
        UniqueConstraint("id", "agent_session_id", name="uq_agent_turn_id_session"),
        ForeignKeyConstraint(
            ["id", "current_run_id"], ["agent_run.turn_id", "agent_run.id"],
            name="fk_agent_turn_current_run", use_alter=True, deferrable=True, initially="DEFERRED",
        ).ddl_if(dialect="postgresql"),
        ForeignKeyConstraint(
            ["id", "result_run_id"], ["agent_run.turn_id", "agent_run.id"],
            name="fk_agent_turn_result_run", use_alter=True, deferrable=True, initially="DEFERRED",
        ).ddl_if(dialect="postgresql"),
        CheckConstraint(
            "result_run_id IS NULL OR (status = 'completed' AND current_run_id IS NOT NULL AND result_run_id = current_run_id)",
            name="ck_agent_turn_result_current",
        ),
        CheckConstraint(
            "(status IN ('running', 'waiting', 'cancel_requested') AND finished_at IS NULL) OR "
            "(status IN ('completed', 'failed', 'cancelled') AND finished_at IS NOT NULL)",
            name="ck_agent_turn_status_finished",
        ),
        CheckConstraint("finished_at >= created_at", name="ck_agent_turn_time_order"),
        Index(
            "uq_agent_turn_one_open_per_session",
            "agent_session_id",
            unique=True,
            postgresql_where=text("finished_at IS NULL"),
            sqlite_where=text("finished_at IS NULL"),
        ),
        Index("ix_agent_turn_session_history", agent_session_id, created_at.desc(), id.desc()),
    )
