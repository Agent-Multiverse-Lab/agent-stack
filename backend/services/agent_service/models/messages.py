"""消息、模型审计和工具调用。"""

from sqlalchemy import JSON, BigInteger, CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import relationship

from backend.infrastructure.database.base import Base

# 消息审计：Model/Tool 生命周期增量事实使用独立 message_type，
# 与普通会话历史隔离；只有终态 State 能按 operation_id 证明的 Model 行才在
# reconcile 时转为普通输出（text）。
MODEL_AUDIT_MESSAGE_TYPE = "model_audit"
TOOL_AUDIT_MESSAGE_TYPE = "tool_audit"
AUDIT_MESSAGE_TYPES = (MODEL_AUDIT_MESSAGE_TYPE, TOOL_AUDIT_MESSAGE_TYPE)


class Message(Base):
    __tablename__ = "message"
    __table_args__ = (
        Index("ix_message_agent_session_id_id", "agent_session_id", "id"),
        # 审计行按 (Run, operation_id) 幂等查找。
        Index("ix_message_run_operation", "agent_run_id", "operation_id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True, comment="消息ID")
    agent_session_id = Column(Integer, ForeignKey("agent_session.id", ondelete="CASCADE"), nullable=False, comment="会话ID")
    agent_run_id = Column(String(64), ForeignKey("agent_run.id", ondelete="SET NULL"), nullable=True, comment="运行ID")
    role = Column(String(16), nullable=False, comment="消息角色")
    content = Column(Text, nullable=False, default="", comment="文本消息内容")
    image_content = Column(Text, nullable=True, comment="图像消息内容")
    msg_metadata = Column(
        JSON,
        nullable=False,
        default=dict,
        server_default="{}",
        comment="单次输入消息元数据",
    )

    status = Column(String(16), nullable=False, default="completed", comment="消息状态，是刚开始，还是执行中还是结束啥的")
    # 消息计时与展示顺序：sequence / started_at / finished_at / duration_ms。
    sequence = Column(BigInteger, nullable=True, comment="同一会话内的稳定展示顺序")
    started_at = Column(DateTime(timezone=True), nullable=True, comment="观察到的开始时间")
    finished_at = Column(DateTime(timezone=True), nullable=True, comment="观察到的结束时间")
    duration_ms = Column(BigInteger, nullable=True, comment="单调时钟计算的操作耗时")
    execution_status = Column(String(32), nullable=True, comment="running/completed/failed/interrupted")
    operation_id = Column(String(128), nullable=True, comment="同一 Run 内的 Model/Tool 稳定来源键")
    usage = Column(JSON, nullable=True, comment="Provider 返回的单次可靠 usage")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), comment="创建时间")
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now(), comment="更新时间")
    message_type = Column(String(30), default="text", comment="消息类型，是普通文本还是工具调用")

    request_id = Column(String(128), nullable=True, index=True, comment="Request ID for idempotency")

    agent_session = relationship("AgentSession", back_populates="messages")
    agent_run = relationship(
        "AgentRun",
        back_populates="messages",
        foreign_keys=[agent_run_id],
    )
    tool_calls = relationship(
        "ToolCall",
        back_populates="message",
        cascade="all, delete-orphan",
    )
    attachment_links = relationship(
        "MessageAttachment",
        back_populates="message",
        cascade="all, delete-orphan",
        order_by="MessageAttachment.position",
    )


class AnswerFeedback(Base):
    """归属沿消息和会话解析，仅保存用户提交的当前值。"""

    __tablename__ = "answer_feedback"
    __table_args__ = (
        UniqueConstraint("message_id", name="uq_answer_feedback_message"),
        CheckConstraint("rating IN ('like', 'dislike')", name="ck_answer_feedback_rating"),
        CheckConstraint("length(reason) <= 2000", name="ck_answer_feedback_reason"),
        Index("ix_answer_feedback_rating_id", "rating", "id"),
    )

    id = Column(Integer, primary_key=True)
    message_id = Column(Integer, ForeignKey("message.id", ondelete="CASCADE"), nullable=False)
    rating = Column(String(7), nullable=False)
    reason = Column(String(2000), nullable=False)


class ToolCall(Base):
    __tablename__ = "tool_call"

    id = Column(Integer, primary_key=True, autoincrement=True, comment="工具调用ID")
    message_id = Column(Integer, ForeignKey("message.id", ondelete="CASCADE"), nullable=False, comment="消息ID")
    tool_call_id = Column(String(255), nullable=True, comment="模型返回的工具调用ID")
    tool_name = Column(String(255), nullable=False, comment="工具名称")
    tool_arguments = Column(JSON, nullable=False, default=dict, comment="工具参数")
    tool_input = Column(JSON , nullable=True, comment="工具输入")
    tool_result = Column(Text, nullable=True, comment="工具结果")
    status = Column(String(16), nullable=True, comment="工具执行状态")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), comment="创建时间")

    message = relationship("Message", back_populates="tool_calls")
