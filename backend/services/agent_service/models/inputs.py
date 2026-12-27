"""输入请求与排队状态。"""

from sqlalchemy import JSON, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func, text
from sqlalchemy.orm import relationship

from backend.infrastructure.database.base import Base


class AgentRunRequest(Base):
    """输入关联与会话等待区；事务由持有会话锁的 Service 编排。"""

    __tablename__ = "agent_run_request"
    __table_args__ = (
        Index("ix_agent_run_request_thread_queued", "thread_id", "queue_seq",
              postgresql_where=text("status = 'queued'"),
              sqlite_where=text("status = 'queued'")),
        Index(
            "uq_agent_run_request_one_queued_steer_per_thread",
            "thread_id",
            unique=True,
            postgresql_where=text("status = 'queued' AND dispatch_policy = 'steer'"),
            sqlite_where=text("status = 'queued' AND dispatch_policy = 'steer'"),
        ),
    )

    request_id = Column(String(128), primary_key=True)
    uid = Column(String(64), nullable=False)
    thread_id = Column(String(64), nullable=False, index=True)
    agent_id = Column(String(128), nullable=False)
    trigger_message_id = Column(
        Integer, ForeignKey("message.id", ondelete="CASCADE"), nullable=False,
    )
    agent_request_config = Column(
        JSON, nullable=False, comment="首次提交时冻结的 Agent 请求配置",
    )
    dispatch_policy = Column(String(16), nullable=False, server_default="enqueue")
    status = Column(
        String(16),
        nullable=False,
        server_default="dispatched",
        comment="请求状态 queued/dispatched/cancelled/rejected/failed",
    )
    queue_seq = Column(Integer, nullable=True)
    dispatched_run_id = Column(
        String(64),
        ForeignKey("agent_run.id", ondelete="SET NULL", name="fk_agent_run_request_dispatched_run"),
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
    trigger_message = relationship("Message")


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
