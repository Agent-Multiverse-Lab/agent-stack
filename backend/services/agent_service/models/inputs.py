"""输入请求与排队状态。"""

from sqlalchemy import JSON, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func, text

from backend.infrastructure.database.base import Base


class AgentInput(Base):
    """每次提交保留一份原始输入。消费后通过执行段关联轮次和正式消息。"""

    __tablename__ = "agent_input"
    __table_args__ = (
        Index("ix_agent_input_thread_queued", "thread_id", "queue_seq",
              postgresql_where=text("status = 'queued'"),
              sqlite_where=text("status = 'queued'")),
        Index(
            "uq_agent_input_one_queued_steer_per_thread",
            "thread_id",
            unique=True,
            postgresql_where=text("status = 'queued' AND dispatch_policy = 'steer'"),
            sqlite_where=text("status = 'queued' AND dispatch_policy = 'steer'"),
        ),
    )

    request_id = Column(String(128), primary_key=True)
    uid = Column(String(64), nullable=False)
    thread_id = Column(
        String(64), ForeignKey("agent_session.thread_id", ondelete="CASCADE", name="fk_agent_input_session"),
        nullable=False, index=True,
    )
    agent_id = Column(String(128), nullable=False)
    content = Column(Text, nullable=False)
    image_content = Column(Text, nullable=True)
    message_type = Column(String(30), nullable=False, default="text")
    msg_metadata = Column(JSON, nullable=False, default=dict)
    agent_request_config = Column(
        JSON, nullable=False, comment="首次提交时冻结的 Agent 请求配置",
    )
    dispatch_policy = Column(String(16), nullable=False, server_default="enqueue")
    status = Column(
        String(16),
        nullable=False,
        server_default="queued",
        comment="请求状态 queued/dispatched/cancelled/rejected/failed",
    )
    queue_seq = Column(Integer, nullable=True)
    dispatched_run_id = Column(
        String(64),
        ForeignKey("agent_run.id", ondelete="SET NULL", name="fk_agent_input_dispatched_run"),
        nullable=True,
        index=True,
        comment="已派发的 AgentRun ID",
    )
    dispatched_at = Column(
        DateTime(timezone=True), nullable=True, comment="派发为 AgentRun 的时间",
    )
    error = Column(Text, nullable=True, comment="请求失败或拒绝时的错误信息")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class AgentInputReceipt(Base):
    """一个用户在一个会话中的一次输入或控制操作。"""

    __tablename__ = "agent_input_receipt"
    __table_args__ = (
        UniqueConstraint("uid", "thread_id", "idempotency_key", name="uq_agent_input_receipt_scope"),
    )

    id = Column(String(64), primary_key=True)
    uid = Column(String(64), nullable=False)
    thread_id = Column(String(64), nullable=False)
    idempotency_key = Column(String(128), nullable=False)
    event_type = Column(String(64), nullable=False)
    intent_hash = Column(String(64), nullable=False)
    input_id = Column(String(128))
    turn_id = Column(String(64))
    run_id = Column(String(64))
    response = Column(JSON(none_as_null=True))
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
