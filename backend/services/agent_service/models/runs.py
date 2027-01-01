"""执行段与每次租约的执行记录。"""

from datetime import datetime

from sqlalchemy import JSON, Boolean, Column, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, String, Text, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.infrastructure.database.base import Base


class AgentRun(Base):
    __tablename__ = "agent_run"
    __table_args__ = (
        ForeignKeyConstraint(
            ["turn_id", "agent_session_id"],
            ["agent_turn.id", "agent_turn.agent_session_id"],
            name="fk_agent_run_turn",
        ),
        UniqueConstraint("turn_id", "id", name="uq_agent_run_turn_id"),
        Index(
            "ix_agent_run_cleanup_pending_thread", "thread_id",
            postgresql_where=text("runtime_cleanup_pending IS TRUE"),
            sqlite_where=text("runtime_cleanup_pending IS TRUE"),
        ),
        Index(
            "ix_agent_run_checkpoint_pending_thread", "thread_id",
            postgresql_where=text("checkpoint_cleanup_pending IS TRUE"),
            sqlite_where=text("checkpoint_cleanup_pending IS TRUE"),
        ),
        Index("ix_agent_run_turn_status", "turn_id", "agent_status"),
        Index("ix_agent_run_lease", "agent_status", "lease_expires_at"),
        Index(
            "ix_agent_run_agent_session_status",
            "agent_session_id",
            "agent_status",
        ),
        Index(
            "uq_agent_run_one_executing_per_thread",
            "thread_id",
            unique=True,
            postgresql_where=text(
                "agent_status IN ('pending', 'running', 'cancel_requested')"
            ),
            sqlite_where=text(
                "agent_status IN ('pending', 'running', 'cancel_requested')"
            ),
        ),
    )

    id = Column(String(64), primary_key=True, comment="运行ID")
    turn_id = Column(String(64), nullable=True, comment="所属轮次ID")
    thread_id = Column(String(64), index=True, nullable=False, comment="会话ID")
    agent_session_id = Column(Integer, ForeignKey("agent_session.id", ondelete="CASCADE"), nullable=False, comment="会话ID")
    uid = Column(String(64), nullable=False, comment="运行发生时的用户归属快照")
    agent_id = Column(String(128), nullable=False, comment="智能体ID")
    run_type = Column(
        String(32),
        nullable=False,
        default="chat",
        server_default="chat",
        index=True,
        comment="运行类型 chat, subagent, resume",
    )
    agent_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending", comment="运行状态 pending, running, cancel_requested, interrupted, yielded, completed, failed, cancelled")

    runtime_cleanup_pending: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false"), comment="等待沙箱服务确认本次执行资源已释放",
    )
    checkpoint_cleanup_pending: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false"), comment="等待 Worker 修复未完成的工具调用",
    )
    worker_id: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="当前执行Worker标识")
    heartbeat_at = Column(DateTime(timezone=True), nullable=True, comment="最近一次租约续期时间")
    lease_expires_at = Column(DateTime(timezone=True), nullable=True, comment="租约到期时间，过期后由 Worker 收敛为终态")

    trigger_message_id = Column(Integer, nullable=True, comment="Input message ID")
    output_message_id = Column(
        Integer,
        ForeignKey("message.id", name="agent_run_output_message_id_fkey", ondelete="SET NULL", use_alter=True),
        nullable=True,
        comment="Output message ID",
    )
    request_id = Column(String(128), unique=True, index=True, nullable=True, comment="请求ID")
    created_by_run_id = Column(String(64), nullable=True, index=True, comment="创建当前 Run 的来源 Run ID")
    run_metadata: Mapped[dict] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
        server_default="{}",
        comment="单次运行元数据",
    )

    error: Mapped[str | None] = mapped_column(Text, nullable=True, comment="错误信息")
    error_type: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="错误信息类型")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, comment="开始时间")
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, comment="结束时间")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), comment="创建时间")
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now(), comment="更新时间")

    messages = relationship(
        "Message",
        back_populates="agent_run",
        foreign_keys="Message.agent_run_id",
    )


class AgentRunExecution(Base):
    """Run 执行记录：执行所有权、租约与结束事实的唯一来源。

    每次 worker 取得 Run 执行所有权时创建一条 execution；同一 Run 只允许一条
    `finished_at IS NULL` 的开放 execution。AgentRun 只保留面向业务查询的聚合
    状态和当前 owner 快照，续租以本表的心跳/租约为准。
    """

    __tablename__ = "agent_run_execution"
    __table_args__ = (
        UniqueConstraint("run_id", "execution_no", name="uq_agent_run_execution_run_no"),
        Index("ix_agent_run_execution_run_alive", "run_id", "finished_at"),
        Index(
            "uq_agent_run_execution_one_open",
            "run_id",
            unique=True,
            postgresql_where=text("finished_at IS NULL"),
            sqlite_where=text("finished_at IS NULL"),
        ),
    )

    id = Column(String(64), primary_key=True, comment="执行记录ID")
    run_id = Column(
        String(64),
        ForeignKey("agent_run.id", ondelete="CASCADE", name="fk_agent_run_execution_run"),
        nullable=False,
        comment="所属Run ID",
    )
    execution_no = Column(Integer, nullable=False, comment="Run内执行序号，从1递增")
    worker_id = Column(String(128), nullable=False, comment="执行Worker标识")
    status = Column(String(32), nullable=False, comment="执行状态 running/completed/failed/cancelled/interrupted/yielded/suspended/retry_released/lease_expired/orphaned")
    started_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), comment="开始时间"
    )
    heartbeat_at = Column(DateTime(timezone=True), nullable=True, comment="本 execution 最近一次续租时间")
    lease_expires_at = Column(DateTime(timezone=True), nullable=True, comment="本 execution 租约到期时间")
    finished_at = Column(DateTime(timezone=True), nullable=True, comment="结束时间")
    error = Column(Text, nullable=True, comment="错误信息")
    error_type = Column(String(64), nullable=True, comment="错误信息类型")
