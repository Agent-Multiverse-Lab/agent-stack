from datetime import datetime
from typing import Literal
from uuid import uuid4

from sqlalchemy import (
    JSON,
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
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.infrastructure.database.api_apps import ApiApplication as ApiApplication
from backend.infrastructure.database.api_apps import AppEndUser as AppEndUser
from backend.infrastructure.database.api_apps import AppKey as AppKey
from backend.infrastructure.database.base import Base
from backend.infrastructure.database.personal_keys import PersonalApiKey as PersonalApiKey
from backend.services.agent_service.models.agent_env import AgentEnvironment as AgentEnvironment
from backend.services.agent_service.models.cooperation_events import CooperationEvent as CooperationEvent
from backend.services.agent_service.models.cooperation_settings import CooperationSettings as CooperationSettings
from backend.services.agent_service.models.docker_sandbox import DockerCommand as DockerCommand
from backend.services.agent_service.models.docker_sandbox import DockerSandbox as DockerSandbox
from backend.services.agent_service.models.inputs import AgentInputReceipt as AgentInputReceipt
from backend.services.agent_service.models.inputs import AgentRunRequest as AgentRunRequest
from backend.services.agent_service.models.messages import AUDIT_MESSAGE_TYPES as AUDIT_MESSAGE_TYPES
from backend.services.agent_service.models.messages import MODEL_AUDIT_MESSAGE_TYPE as MODEL_AUDIT_MESSAGE_TYPE
from backend.services.agent_service.models.messages import TOOL_AUDIT_MESSAGE_TYPE as TOOL_AUDIT_MESSAGE_TYPE
from backend.services.agent_service.models.messages import AnswerFeedback as AnswerFeedback
from backend.services.agent_service.models.messages import Message as Message
from backend.services.agent_service.models.messages import ToolCall as ToolCall
from backend.services.agent_service.models.runs import AgentRun as AgentRun
from backend.services.agent_service.models.runs import AgentRunExecution as AgentRunExecution
from backend.services.agent_service.models.sandbox_settings import SandboxOperation as SandboxOperation
from backend.services.agent_service.models.sandbox_settings import SandboxSettings as SandboxSettings
from backend.services.agent_service.models.sessions import AgentSession as AgentSession
from backend.services.agent_service.models.sessions import AgentSessionRelation as AgentSessionRelation
from backend.services.agent_service.models.turns import AgentTurn as AgentTurn
from backend.services.extension_service.mcp.models import PersonalMcp as PersonalMcp
from backend.services.extension_service.web.models import WebSearchSettings as WebSearchSettings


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
    is_app_user = Column(Boolean, nullable=False, default=False, server_default=false())
    is_active = Column(Boolean, nullable=False, default=True, comment="是否启用")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(
        ), comment="创建时间")
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now(), comment="更新时间")


class UserMemory(Base):
    """每个账户独立维护一份长期记忆及其启用状态。"""

    __tablename__ = "user_memory"

    uid = Column(String, ForeignKey("user.uid", ondelete="CASCADE"), primary_key=True)
    enable_memory = Column(Boolean, nullable=False, default=True)
    content = Column(Text, nullable=False, default="")
    revision = Column(Integer, nullable=False, default=0)


class Project(Base):
    """当前用户的会话归组。"""

    __tablename__ = "project"
    __table_args__ = (
        Index("ix_project_user_list", "uid", "deleted_at", "pinned_at", "updated_at", "id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(String(64), unique=True, index=True, nullable=False)
    uid = Column(String(64), nullable=False, index=True)
    selection_status = Column(String(16), nullable=False, default="selectable", server_default="selectable")
    managed = Column(Boolean, nullable=False, default=False, server_default=false())
    workdir_path = Column(String(1024), nullable=True, comment="个人工作区内的相对目录，空值保留旧工作区")
    name = Column(String(255), nullable=False)
    pinned_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
    deleted_at = Column(DateTime(timezone=True), nullable=True)


class Agent(Base):
    __tablename__ = "agent"

    id = Column(Integer, primary_key=True, autoincrement=True, comment="智能体ID")
    slug = Column(String(128), unique=True, index=True, nullable=False, comment="URL 标识")
    backend_id = Column(String(128), nullable=False, comment="执行图标识")
    name = Column(String(128), nullable=False, comment="智能体名称")
    description = Column(Text, nullable=False, default="", comment="智能体描述")
    agent_config = Column(JSON, nullable=False, default=dict, comment="智能体配置")
    internal_only = Column(Boolean, nullable=False, default=True, comment="是否仅内部可见")
    enabled = Column(Boolean, nullable=False, default=True, comment="是否启用")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), comment="创建时间")
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now(), comment="更新时间")


class Skill(Base):
    __tablename__ = "skill"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True, comment="技能ID")
    uid: Mapped[str | None] = mapped_column(String(64), ForeignKey("user.uid", ondelete="SET NULL"), nullable=True, comment="创建用户ID")
    slug: Mapped[str] = mapped_column(String(128), unique=True, index=True, nullable=False, comment="URL 友好的稳定标识")
    name: Mapped[str] = mapped_column(String(128), nullable=False, comment="技能名称")
    skill_type: Mapped[str] = mapped_column(String(32), nullable=False, default="general", comment="技能类型")
    description: Mapped[str] = mapped_column(Text, nullable=False, default="", comment="技能描述")
    instruction: Mapped[str] = mapped_column(Text, nullable=False, default="", comment="技能说明")
    skill_assets: Mapped[dict[str, str]] = mapped_column(JSON, nullable=False, default=dict, comment="示例、规则、模板等技能资产")
    visibility: Mapped[Literal["private", "shared"]] = mapped_column(String(16), nullable=False, default="private", comment="private 个人，shared 共享")
    source_type: Mapped[str] = mapped_column(String(32), nullable=False, default="upload", server_default="upload")
    version: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="包声明的版本")
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="完整文件树 SHA256")
    revision: Mapped[str] = mapped_column(String(32), nullable=False, default=lambda: uuid4().hex, comment="写入校验令牌")
    share_config: Mapped[dict[str, list[str]]] = mapped_column(JSON, nullable=False, default=dict, server_default="{}", comment="共享读取用户范围")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, comment="是否启用")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), comment="创建时间")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now(), comment="更新时间")
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="skill创建记录")
    updated_by: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="skill修改记录")

    user = relationship("User")
    agents: Mapped[list[Agent]] = relationship("Agent", secondary="skill_agent", order_by="Agent.slug", lazy="raise")


class SkillVersion(Base):
    """某次发版的完整文件树，归属与访问权限由当前 Skill 决定。"""

    __tablename__ = "skill_version"
    __table_args__ = (
        UniqueConstraint("skill_id", "version", name="uq_skill_version_version"),
        UniqueConstraint("skill_id", "content_hash", name="uq_skill_version_content_hash"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    skill_id: Mapped[int] = mapped_column(Integer, ForeignKey("skill.id", ondelete="CASCADE"), nullable=False)
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    instruction: Mapped[str] = mapped_column(Text, nullable=False)
    skill_assets: Mapped[dict[str, str]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class SkillAgent(Base):
    __tablename__ = "skill_agent"

    skill_id: Mapped[int] = mapped_column(Integer, ForeignKey("skill.id", ondelete="CASCADE"), primary_key=True)
    agent_id: Mapped[int] = mapped_column(Integer, ForeignKey("agent.id", ondelete="CASCADE"), primary_key=True, index=True)


class SkillToolReceipt(Base):
    """安装待审与改进线索由执行段持有，重放沿用同一条记录。"""

    __tablename__ = "skill_tool_receipt"
    __table_args__ = (UniqueConstraint("run_id", "tool_call_id", name="uq_skill_tool_receipt_call"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid4().hex)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("agent_run.id", ondelete="CASCADE"))
    tool_call_id: Mapped[str] = mapped_column(String(256))
    action: Mapped[str] = mapped_column(String(32))
    arguments: Mapped[dict] = mapped_column(JSON)
    slug: Mapped[str | None] = mapped_column(String(64))
    draft_id: Mapped[str | None] = mapped_column(String(32))
    confirmed: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class SkillInstallDraft(Base):
    __tablename__ = "skill_install_draft"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid4().hex)
    uid: Mapped[str] = mapped_column(String(64), ForeignKey("user.uid", ondelete="CASCADE"), nullable=False, index=True)
    instruction: Mapped[str] = mapped_column(Text, nullable=False)
    skill_assets: Mapped[dict[str, str]] = mapped_column(JSON, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)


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

    processing_params = Column(JSON, nullable=False, server_default="{}")
    content_hash = Column(String(64))
    markdown_revision = Column(Integer, nullable=False, server_default="0")
    processing_task_id = Column(String(64))
    index_generation = Column(String(32), comment="已发布的分块代次，旧索引为空")
    knowledge_base = relationship("KnowledgeBase", back_populates="files")
    __table_args__ = (Index("uq_knowledge_file_sibling", kb_id, func.coalesce(folder_id, ""), original_file_name, unique=True),)


class KnowledgeMcpKey(Base):
    """只读单库 MCP 授权。仅签发响应包含明文。"""

    __tablename__ = "knowledge_mcp_key"

    id = Column(String(32), primary_key=True)
    kb_id = Column(String(128), ForeignKey("knowledge_base.kb_id", ondelete="CASCADE"), nullable=False, index=True)
    uid = Column(String(128), ForeignKey("user.uid", ondelete="CASCADE"), nullable=False)
    name = Column(String(80), nullable=False)
    prefix = Column(String(16), nullable=False)
    digest = Column(String(64), nullable=False, unique=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    expires_at = Column(DateTime(timezone=True), nullable=False)


class Department(Base):
    """部门的启停状态决定成员能否使用部门授权。"""

    __tablename__ = "department"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(50), unique=True, nullable=False)
    description = Column(String(255), nullable=False, server_default="")
    is_active = Column(Boolean, nullable=False, server_default=true())
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class KnowledgeIdentity(Base):
    """独立知识角色与可撤销的部门授权分开保存。"""

    __tablename__ = "knowledge_identity"

    uid = Column(String(128), ForeignKey("user.uid", ondelete="CASCADE"), primary_key=True)
    role = Column(String(16), nullable=False, server_default="user")
    department_id = Column(
        Integer, ForeignKey("department.id", name="fk_knowledge_identity_department", ondelete="RESTRICT"), index=True
    )
    is_department_admin = Column(Boolean, nullable=False, server_default=false())
    __table_args__ = (
        CheckConstraint("role IN ('user', 'admin', 'superadmin')", name="ck_knowledge_role"),
        CheckConstraint("NOT is_department_admin OR department_id IS NOT NULL", name="ck_department_admin"),
    )


class KnowledgeStage(Base):
    """仅凭暂存标识无法跨用户、跨库领取原件。"""

    __tablename__ = "knowledge_stage"

    stage_id = Column(String(32), primary_key=True)
    kb_id = Column(String(128), ForeignKey("knowledge_base.kb_id", ondelete="CASCADE"), nullable=True, index=True)
    uid = Column(String(128), nullable=False)
    filename = Column(String(512), nullable=False)
    content_type = Column(String(128), nullable=False)
    digest = Column(String(64), nullable=False)
    object_name = Column(String(1024), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)


class KnowledgeImport(Base):
    __tablename__ = "knowledge_import"

    uid = Column(String(128), primary_key=True)
    import_id = Column(String(128), primary_key=True)
    kb_id = Column(String(128), ForeignKey("knowledge_base.kb_id", ondelete="CASCADE"), nullable=False, index=True)
    fingerprint = Column(String(64), nullable=False)
    response = Column(JSON, nullable=False)


class KnowledgeChunk(Base):
    """源文、坐标和可重放的抽取证据随当前代次一起发布。"""

    __tablename__ = "knowledge_chunk"

    chunk_id = Column(String(100), primary_key=True)
    file_id = Column(String(64), ForeignKey("knowledge_file.file_id", ondelete="CASCADE"), nullable=False)
    kb_id = Column(String(128), ForeignKey("knowledge_base.kb_id", ondelete="CASCADE"), nullable=False, index=True)
    generation = Column(String(64), nullable=False)
    chunk_index = Column(Integer, nullable=False)
    content = Column(Text, nullable=False)
    location = Column(JSON, nullable=False)
    extraction = Column(JSON)
    extraction_error = Column(Text)
    __table_args__ = (UniqueConstraint("file_id", "chunk_index", name="uq_knowledge_chunk_order"),)


class KnowledgeDataset(Base):
    __tablename__ = "knowledge_dataset"

    dataset_id = Column(String(32), primary_key=True)
    kb_id = Column(String(128), ForeignKey("knowledge_base.kb_id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(255), nullable=False)
    items = Column(JSON, nullable=False)
    generation_params = Column(JSON)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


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
    __table_args__ = (
        Index("ix_agent_schedule_due", "enabled", "next_fire_at"),
        Index("uq_agent_schedule_create_key", "uid", "create_key", unique=True),
    )

    schedule_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str | None] = mapped_column(String(255))
    create_key: Mapped[str | None] = mapped_column(String(36))
    create_signature: Mapped[str | None] = mapped_column(String(64))
    uid: Mapped[str] = mapped_column(String(128), ForeignKey("user.uid", ondelete="CASCADE"), nullable=False, index=True)
    thread_id: Mapped[str] = mapped_column(String(64), nullable=False)
    agent_id: Mapped[str] = mapped_column(String(128), nullable=False)
    query: Mapped[str] = mapped_column(Text, nullable=False)
    model_spec: Mapped[str | None] = mapped_column(String(512))
    next_fire_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    interval_minutes: Mapped[int | None] = mapped_column(Integer)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_fire_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_request_id: Mapped[str | None] = mapped_column(String(128))
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AgentScheduleOccurrence(Base):
    """每次到期的派发意图。实际执行状态由对应请求和轮次提供。"""

    __tablename__ = "agent_schedule_occurrence"
    __table_args__ = (
        UniqueConstraint("schedule_id", "scheduled_for", name="uq_agent_schedule_occurrence_due"),
        CheckConstraint(
            "status IN ('dispatching', 'submitted', 'skipped', 'cancelled', 'failed')",
            name="ck_agent_schedule_occurrence_status",
        ),
        Index("ix_agent_schedule_recovery", "status", "updated_at", "occurrence_id"),
    )

    occurrence_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    schedule_id: Mapped[str] = mapped_column(String(32), ForeignKey("agent_schedule.schedule_id", ondelete="CASCADE"), nullable=False)
    scheduled_for: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    trigger: Mapped[str] = mapped_column(String(16), nullable=False, server_default="scheduled")
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
