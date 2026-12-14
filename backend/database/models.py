from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
)
from sqlalchemy.orm import relationship

from backend.database.base import Base

# 消息审计：Model/Tool 生命周期增量事实使用独立 message_type，
# 与普通会话历史隔离；只有终态 State 能按 operation_id 证明的 Model 行才在
# reconcile 时转为普通输出（text）。
MODEL_AUDIT_MESSAGE_TYPE = "model_audit"
TOOL_AUDIT_MESSAGE_TYPE = "tool_audit"
AUDIT_MESSAGE_TYPES = (MODEL_AUDIT_MESSAGE_TYPE, TOOL_AUDIT_MESSAGE_TYPE)


class ModelProvider(Base):
    """平台共享的模型供应商配置（支持 Chat / Embedding / Rerank）。"""

    __tablename__ = "model_provider"

    provider_id = Column(String(64), primary_key=True, comment="模型供应商唯一标识")
    name = Column(String(255), nullable=False, comment="供应商展示名称")
    base_url = Column(Text, nullable=False, comment="Chat 接口基础地址")
    embedding_base_url = Column(
        Text, nullable=False, default="", server_default="", comment="Embedding 接口基础地址"
    )
    rerank_base_url = Column(
        Text, nullable=False, default="", server_default="", comment="Rerank 接口基础地址"
    )
    protocol = Column(
        String(32), nullable=False, comment="模型协议类型（openai_compatible/anthropic/gemini）"
    )
    api_key = Column(String, nullable=False, default="", comment="API 密钥")
    api_key_env = Column(
        String(128), nullable=False, default="", server_default="", comment="API 密钥环境变量名"
    )
    extra_headers = Column(JSON, nullable=False, default=dict, comment="附加请求头配置")
    is_enabled = Column(
        Boolean, nullable=False, default=False, server_default=false(), comment="是否启用该供应商"
    )
    enabled_models = Column(
        JSON, nullable=False, default=list, comment="已启用的模型清单（含分类与能力）"
    )
    created_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), comment="创建时间"
    )
    updated_at = Column(
        DateTime(timezone=True), nullable=False,
        server_default=func.now(), onupdate=func.now(), comment="更新时间",
    )


class User(Base):
    __tablename__ = "user"

    id = Column(Integer, primary_key=True, autoincrement=True, comment="用户自增ID")
    email = Column(String(255), unique=True, index=True, nullable=False, comment="登录邮箱")
    uid = Column(String, nullable=False, unique=True, index=True, comment="登录标识")  

    password_hash = Column(String(255), nullable=False, comment="密码哈希")
    is_active = Column(Boolean, nullable=False, default=True, comment="是否启用")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(
        ), comment="创建时间")
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now(), comment="更新时间")


class Project(Base):
    """当前用户的会话归组。"""

    __tablename__ = "project"
    __table_args__ = (
        Index("ix_project_user_list", "uid", "deleted_at", "pinned_at", "updated_at", "id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(String(64), unique=True, index=True, nullable=False)
    uid = Column(String(64), nullable=False, index=True)
    name = Column(String(255), nullable=False)
    pinned_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
    deleted_at = Column(DateTime(timezone=True), nullable=True)


class Conversation(Base):
    __tablename__ = "conversation"
    __table_args__ = (
        Index("ix_conversation_project_list", "uid", "deleted_at", "project_id", "pinned_at", "updated_at", "id"),
        Index(
            "ix_conversation_thread_list",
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
    project_id = Column(String(64), ForeignKey("project.project_id", ondelete="SET NULL"), nullable=True, index=True)
    pinned_at = Column(DateTime(timezone=True), nullable=True)
    conversation_metadata = Column(JSON, nullable=False, default=dict, comment="会话元数据")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), comment="创建时间")
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now(), comment="更新时间")
    deleted_at = Column(DateTime(timezone=True), nullable=True, comment="软删除时间")

    messages = relationship("Message", back_populates="conversation", cascade="all, delete-orphan", order_by="Message.created_at")


class SubAgentConversationRelation(Base):
    """父 Agent 会话与子 Agent 会话之间可审计、可软删除的关系。"""

    __tablename__ = "subagent_conversation_relation"
    __table_args__ = (
        CheckConstraint(
            "parent_conversation_id <> child_conversation_id",
            name="ck_subagent_conversation_relation_not_self",
        ),
        Index(
            "uq_subagent_conversation_relation_active_child",
            "child_conversation_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
            sqlite_where=text("deleted_at IS NULL"),
        ),
        Index(
            "ix_subagent_conversation_relation_active_parent",
            "uid",
            "parent_conversation_id",
            postgresql_where=text("deleted_at IS NULL"),
            sqlite_where=text("deleted_at IS NULL"),
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True, comment="子代理会话关系ID")
    uid = Column(String(64), nullable=False, comment="关系所属用户")
    parent_conversation_id = Column(
        Integer,
        ForeignKey("conversation.id", ondelete="CASCADE"),
        nullable=False,
        comment="父 Agent 会话ID",
    )
    child_conversation_id = Column(
        Integer,
        ForeignKey("conversation.id", ondelete="CASCADE"),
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


class Message(Base):
    __tablename__ = "message"
    __table_args__ = (
        Index("ix_message_conversation_id_id", "conversation_id", "id"),
        # 审计行按 (Run, operation_id) 幂等查找。
        Index("ix_message_run_operation", "agent_run_id", "operation_id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True, comment="消息ID")
    conversation_id = Column(Integer, ForeignKey("conversation.id", ondelete="CASCADE"), nullable=False, comment="会话ID")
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

    request_id = Column(String(64), nullable=True, index=True, comment="Request ID for idempotency")

    conversation = relationship("Conversation", back_populates="messages")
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


class AgentRun(Base):
    __tablename__ = "agent_run"
    __table_args__ = (
        Index(
            "ix_agent_run_conversation_status",
            "conversation_id",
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
    thread_id = Column(String(64), index=True, nullable=False, comment="会话ID")
    conversation_id = Column(Integer, ForeignKey("conversation.id", ondelete="CASCADE"), nullable=False, comment="会话ID")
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
    agent_status = Column(String(32), nullable=False, default="pending", comment="运行状态 pending, running, cancel_requested, interrupted, completed, failed, cancelled")

    worker_id = Column(String(128), nullable=True, comment="当前执行Worker标识")
    heartbeat_at = Column(DateTime(timezone=True), nullable=True, comment="最近一次租约续期时间")
    lease_expires_at = Column(DateTime(timezone=True), nullable=True, comment="租约到期时间，过期后由 Worker 收敛为终态")

    trigger_message_id = Column(Integer, nullable=True, comment="Input message ID")
    output_message_id = Column(
        Integer,
        ForeignKey("message.id", ondelete="SET NULL"),
        nullable=True,
        comment="Output message ID",
    )
    request_id = Column(String(128), unique=True, index=True, nullable=True, comment="请求ID")
    created_by_run_id = Column(String(64), nullable=True, index=True, comment="创建当前 Run 的来源 Run ID")
    run_metadata = Column(
        JSON,
        nullable=False,
        default=dict,
        server_default="{}",
        comment="单次运行元数据",
    )

    error = Column(Text, nullable=True, comment="错误信息")
    error_type = Column(String(64), nullable=True, comment="错误信息类型")
    started_at = Column(DateTime(timezone=True), nullable=True, comment="开始时间")
    finished_at = Column(DateTime(timezone=True), nullable=True, comment="结束时间")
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
    status = Column(String(32), nullable=False, comment="执行状态 running/completed/failed/cancelled/interrupted/retry_released/lease_expired/orphaned")
    started_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), comment="开始时间"
    )
    heartbeat_at = Column(DateTime(timezone=True), nullable=True, comment="本 execution 最近一次续租时间")
    lease_expires_at = Column(DateTime(timezone=True), nullable=True, comment="本 execution 租约到期时间")
    finished_at = Column(DateTime(timezone=True), nullable=True, comment="结束时间")
    error = Column(Text, nullable=True, comment="错误信息")
    error_type = Column(String(64), nullable=True, comment="错误信息类型")


class Agent(Base):
    __tablename__ = "agent"

    id = Column(Integer, primary_key=True, autoincrement=True, comment="智能体ID")
    slug = Column(String(128), unique=True, index=True, nullable=False, comment="URL 标识")
    backend_id = Column(String(128), nullable=False, comment="虚拟文件系统")
    name = Column(String(128), nullable=False, comment="智能体名称")
    role = Column(String(32), nullable=False, default="orchestrator", comment="智能体角色")
    is_subagent = Column(Boolean, nullable=False, default=False, server_default=false(), comment="是否为子智能体")
    description = Column(Text, nullable=False, default="", comment="智能体描述")
    agent_config = Column(JSON, nullable=False, default=dict, comment="智能体配置")
    internal_only = Column(Boolean, nullable=False, default=True, comment="是否仅内部可见")
    enabled = Column(Boolean, nullable=False, default=True, comment="是否启用")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), comment="创建时间")
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now(), comment="更新时间")


class Skill(Base):
    __tablename__ = "skill"

    id = Column(Integer, primary_key=True, autoincrement=True, comment="技能ID")
    uid = Column(String(64), ForeignKey("user.uid", ondelete="SET NULL"), nullable=True, comment="创建用户ID")
    slug = Column(String(128), unique=True, index=True, nullable=False, comment="URL 友好的稳定标识")
    name = Column(String(128), nullable=False, comment="技能名称")
    skill_type = Column(String(32), nullable=False, default="general", comment="技能类型")
    description = Column(Text, nullable=False, default="", comment="技能描述")
    instruction = Column(Text, nullable=False, default="", comment="技能说明")
    skill_assets = Column(JSON, nullable=False, default=dict, comment="示例、规则、模板等技能资产")
    visibility = Column(String(16), nullable=False, default="private", comment="可见范围")
    enabled = Column(Boolean, nullable=False, default=True, comment="是否启用")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), comment="创建时间")
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now(), comment="更新时间")
    created_by = Column(String(64), nullable=True, comment="skill创建记录")
    updated_by = Column(String(64), nullable=True, comment="skill修改记录")
        
    user = relationship("User")


class Attachment(Base):
    __tablename__ = "attachment"
    __table_args__ = (
        UniqueConstraint("file_id", name="uq_attachment_file_id"),
        Index("ix_attachment_user_library", "user_id", "deleted_at", "id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True, comment="附件ID")
    file_id = Column(String(36), nullable=False, comment="附件业务标识")
    user_id = Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, comment="所属用户ID")
    file_name = Column(String(255), nullable=False, comment="文件名")
    content_type = Column(String(128), nullable=False, comment="文件 MIME 类型")
    file_size = Column(Integer, nullable=False, comment="文件字节数")
    object_name = Column(String(1024), nullable=False, comment="当前 RustFS 对象名")
    deleted_at = Column(DateTime(timezone=True), nullable=True, comment="删除时间")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), comment="创建时间")
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now(), comment="更新时间")

    user = relationship("User")
    message_links = relationship(
        "MessageAttachment",
        back_populates="attachment",
        passive_deletes=True,
    )


class MessageAttachment(Base):
    """记录消息对用户附件的引用。"""

    __tablename__ = "message_attachment"
    __table_args__ = (
        UniqueConstraint(
            "message_id",
            "position",
            name="uq_message_attachment_position",
        ),
        Index("ix_message_attachment_attachment_id", "attachment_id"),
    )

    message_id = Column(
        Integer,
        ForeignKey("message.id", ondelete="CASCADE"),
        primary_key=True,
    )
    attachment_id = Column(
        Integer,
        ForeignKey("attachment.id", ondelete="CASCADE"),
        primary_key=True,
    )
    position = Column(Integer, nullable=False)

    message = relationship("Message", back_populates="attachment_links")
    attachment = relationship("Attachment", back_populates="message_links")


class KnowledgeBase(Base):
    """用户拥有的逻辑知识库。"""

    __tablename__ = "knowledge_base"
    __table_args__ = (Index("uq_knowledge_base_owner_name", "uid", "name", unique=True),)

    kb_id = Column(String(128), primary_key=True, comment="知识库业务标识")
    uid = Column(
        String(128),
        ForeignKey("user.uid", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="所属用户",
    )
    name = Column(String(255), nullable=False, comment="知识库名称")
    description = Column(Text, nullable=False, default="", comment="知识库描述")
    settings = Column(JSON, nullable=False, default=dict, server_default="{}")
    status = Column(
        String(32),
        nullable=False,
        default="active",
        index=True,
        comment="知识库状态",
    )
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        comment="创建时间",
    )
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
        comment="更新时间",
    )

    files = relationship(
        "KnowledgeFile",
        back_populates="knowledge_base",
        cascade="all, delete-orphan",
    )


class KnowledgeFile(Base):
    """知识库中的独立文件及其解析生命周期。"""

    __tablename__ = "knowledge_file"

    file_id = Column(String(64), primary_key=True, comment="文件业务标识")
    kb_id = Column(
        String(128),
        ForeignKey("knowledge_base.kb_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="所属知识库",
    )
    folder_id = Column(String(64), ForeignKey("knowledge_folder.folder_id", ondelete="SET NULL"), nullable=True, index=True)
    original_file_name = Column(String(512), nullable=False, comment="原始文件名")
    original_object_name = Column(
        String(1024),
        nullable=False,
        unique=True,
        comment="原文件 RustFS 对象名",
    )
    markdown_object_name = Column(
        String(1024),
        nullable=True,
        comment="解析后 Markdown 对象名",
    )
    content_type = Column(String(128), nullable=False, comment="原文件 MIME 类型")
    file_size = Column(Integer, nullable=False, comment="原文件字节数")
    status = Column(
        String(32),
        nullable=False,
        default="uploaded",
        index=True,
        comment="uploaded/parsing/parsed/indexing/indexed/failed",
    )
    error_message = Column(Text, nullable=True, comment="最近一次处理错误")
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        comment="创建时间",
    )
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
        comment="更新时间",
    )

    markdown_revision = Column(Integer, nullable=False, server_default="0")
    processing_task_id = Column(String(64))
    index_generation = Column(String(32), comment="已发布的分块代次，旧索引为空")
    knowledge_base = relationship("KnowledgeBase", back_populates="files")
    __table_args__ = (
        Index("uq_knowledge_file_sibling", kb_id, func.coalesce(folder_id, ""), original_file_name, unique=True),
    )


class KnowledgeEmbeddingBinding(Base):
    """持久化知识库唯一的 Embedding 与向量集合契约。"""

    __tablename__ = "knowledge_embedding_binding"

    uid = Column(
        String(128),
        ForeignKey("user.uid", ondelete="CASCADE"),
        primary_key=True,
    )
    kb_id = Column(
        String(128),
        ForeignKey("knowledge_base.kb_id", ondelete="CASCADE"),
        primary_key=True,
    )
    collection_name = Column(String(64), nullable=False)
    embedding_model_spec = Column(String(255), nullable=False)
    embedding_dimension = Column(Integer, nullable=False)
    embedding_batch_size = Column(Integer, nullable=False)
    created_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class Knowledge(Base):
    __tablename__ = "knowledge"

    id = Column(Integer, primary_key=True, autoincrement=True, comment="知识库ID")
    uid = Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, comment="用户ID")
    kind = Column(String(32), nullable=False, default="screenplay", comment="知识库类型")
    title = Column(String(255), nullable=False, comment="标题")
    summary = Column(Text, nullable=False, default="", comment="摘要")
    content_text = Column(Text, nullable=True, comment="文本内容")
    knowlege_file_name = Column(String(512), nullable=True, comment="文件名")
    knowlege_file_name_og = Column(String(512), nullable=True, comment="原始文件名")
    knowlege_file_path = Column(String(1024), nullable=True, comment="原始文件RustFS路径")
    knowlege_file_minio_url = Column(String(1024), nullable=True, comment="原始文件RustFS URL")
    knowlege_markdown = Column(String(1024), nullable=True, comment="解析后Markdown文件路径")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), comment="创建时间")
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now(), comment="更新时间")


class KnowledgeFolder(Base):
    __tablename__ = "knowledge_folder"

    folder_id = Column(String(64), primary_key=True)
    kb_id = Column(String(128), ForeignKey("knowledge_base.kb_id", ondelete="CASCADE"), nullable=False, index=True)
    parent_id = Column(String(64), ForeignKey("knowledge_folder.folder_id", ondelete="CASCADE"), nullable=True)
    name = Column(String(255), nullable=False)

    __table_args__ = (
        Index("uq_knowledge_folder_sibling", kb_id, func.coalesce(parent_id, ""), name, unique=True),
    )


class KnowledgeCleanup(Base):
    """外部清理记录独立于库和文件，删除业务行后保留。"""

    __tablename__ = "knowledge_cleanup"

    id = Column(String(32), primary_key=True)
    kind = Column(String(32), nullable=False)
    payload = Column(JSON, nullable=False)
    attempts = Column(Integer, nullable=False, server_default="0")
    available_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), index=True)
    last_error = Column(Text)
    wait_for_token = Column(String(32))


class KnowledgeTask(Base):
    __tablename__ = "knowledge_task"

    task_id = Column(String(64), primary_key=True)
    kb_id = Column(String(128), ForeignKey("knowledge_base.kb_id", ondelete="CASCADE"), nullable=False, index=True)
    uid = Column(String(128), ForeignKey("user.uid", ondelete="CASCADE"), nullable=False, index=True)
    operation = Column(String(32), nullable=False)
    status = Column(String(32), nullable=False, default="pending")
    payload = Column(JSON, nullable=False, default=dict)
    results = Column(JSON, nullable=False, default=list)
    report = Column(JSON, nullable=True)
    error = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    finished_at = Column(DateTime(timezone=True), nullable=True)
    stage = Column(String(32), nullable=True)
    started_at = Column(DateTime(timezone=True))
    lease_token = Column(String(32))
    lease_expires_at = Column(DateTime(timezone=True))
    attempts = Column(Integer, nullable=False, server_default="0")
    cancel_requested = Column(Boolean, nullable=False, server_default=false())

    __table_args__ = (
        Index("ix_knowledge_task_dispatch", "status", "lease_expires_at", "created_at"),
        Index("ix_knowledge_task_owner", "uid", "created_at", "task_id"),
    )


class AgentSchedule(Base):
    """定时向已有会话提交普通 Agent 请求。"""

    __tablename__ = "agent_schedule"
    __table_args__ = (Index("ix_agent_schedule_due", "enabled", "next_fire_at"),)

    schedule_id = Column(String(32), primary_key=True)
    uid = Column(String(128), ForeignKey("user.uid", ondelete="CASCADE"), nullable=False, index=True)
    thread_id = Column(String(64), nullable=False)
    agent_id = Column(String(128), nullable=False)
    query = Column(Text, nullable=False)
    model_spec = Column(String(512))
    next_fire_at = Column(DateTime(timezone=True))
    interval_minutes = Column(Integer)
    enabled = Column(Boolean, nullable=False, default=True)
    last_fire_at = Column(DateTime(timezone=True))
    last_request_id = Column(String(128))
    last_error = Column(Text)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
