"""会话和父子会话关系。"""

from sqlalchemy import JSON, Boolean, CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String, func, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.infrastructure.database.base import Base


class AgentSession(Base):
    __tablename__ = "agent_session"
    __table_args__ = (
        Index(
            "uq_agent_session_tree_path", "uid", "tree_root_thread_id", "cooperation_path",
            unique=True, postgresql_where=text("deleted_at IS NULL"), sqlite_where=text("deleted_at IS NULL"),
        ),
        Index("ix_agent_session_project_list", "uid", "deleted_at", "project_id", "pinned_at", "updated_at", "id"),
        Index(
            "ix_agent_session_thread_list",
            "uid",
            "deleted_at",
            "updated_at",
            "id",
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True, comment="会话表主键")
    uid = Column(String(64), index=True, nullable=False, comment="uid")
    thread_id = Column(String(64), unique=True, index=True, nullable=False, comment="会话的thread_id")
    agent_id = Column(String(64), index=True, nullable=False, comment="当前会话绑定的agent")
    title = Column(String(255), nullable=False, comment="会话标题")
    workdir_path = Column(String(1024), nullable=True, comment="个人工作区内的相对目录，空值保留旧工作区")
    project_id = Column(String(64), ForeignKey("project.project_id", ondelete="SET NULL"), nullable=True, index=True)
    tree_root_thread_id = Column(String(64), nullable=True)
    cooperation_stopped = Column(Boolean, nullable=False, server_default=text("false"), default=False)
    queue_paused = Column(Boolean, nullable=False, server_default=text("false"), default=False)
    cooperation_name = Column(String(64), nullable=True)
    cooperation_path = Column(String(1024), nullable=True)
    config_snapshot: Mapped[dict] = mapped_column(JSON(none_as_null=True), nullable=False, default=dict)
    pinned_at = Column(DateTime(timezone=True), nullable=True)
    agent_session_metadata: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict, comment="会话元数据")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), comment="创建时间")
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now(), comment="更新时间")
    deleted_at = Column(DateTime(timezone=True), nullable=True, comment="软删除时间")

    messages = relationship("Message", back_populates="agent_session", cascade="all, delete-orphan", order_by="Message.created_at")


class AgentSessionRelation(Base):
    """父 Agent 会话与子 Agent 会话之间可审计、可软删除的关系。"""

    __tablename__ = "agent_session_relation"
    __table_args__ = (
        CheckConstraint(
            "parent_agent_session_id <> child_agent_session_id",
            name="ck_subagent_session_relation_not_self",
        ),
        Index(
            "uq_subagent_session_relation_active_child",
            "child_agent_session_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
            sqlite_where=text("deleted_at IS NULL"),
        ),
        Index(
            "ix_subagent_session_relation_active_parent",
            "uid",
            "parent_agent_session_id",
            postgresql_where=text("deleted_at IS NULL"),
            sqlite_where=text("deleted_at IS NULL"),
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True, comment="子代理会话关系ID")
    uid = Column(String(64), nullable=False, comment="关系所属用户")
    parent_agent_session_id = Column(
        Integer,
        ForeignKey("agent_session.id", ondelete="CASCADE"),
        nullable=False,
        comment="父 Agent 会话ID",
    )
    child_agent_session_id = Column(
        Integer,
        ForeignKey("agent_session.id", ondelete="CASCADE"),
        nullable=False,
        comment="子 Agent 会话ID",
    )
    created_by_run_id = Column(
        String(64),
        ForeignKey("agent_run.id", ondelete="RESTRICT"),
        nullable=False,
        comment="创建关系的父 Agent Run ID",
    )
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), comment="关系创建时间")
    deleted_at = Column(DateTime(timezone=True), nullable=True, comment="关系解除时间")
