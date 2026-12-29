"""PostgreSQL 业务表初始结构。后续变更通过新版本追加。"""

import sqlalchemy as sa
from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False, comment="智能体ID"),
        sa.Column("slug", sa.String(length=128), nullable=False, comment="URL 标识"),
        sa.Column("backend_id", sa.String(length=128), nullable=False, comment="执行图标识"),
        sa.Column("name", sa.String(length=128), nullable=False, comment="智能体名称"),
        sa.Column("description", sa.Text(), nullable=False, comment="智能体描述"),
        sa.Column("agent_config", sa.JSON(), nullable=False, comment="智能体配置"),
        sa.Column("internal_only", sa.Boolean(), nullable=False, comment="是否仅内部可见"),
        sa.Column("enabled", sa.Boolean(), nullable=False, comment="是否启用"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="更新时间",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_agent_slug"), "agent", ["slug"], unique=True)

    op.create_table(
        "agent_input_receipt",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("uid", sa.String(length=64), nullable=False),
        sa.Column("thread_id", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("intent_hash", sa.String(length=64), nullable=False),
        sa.Column("input_id", sa.String(length=128), nullable=True),
        sa.Column("turn_id", sa.String(length=64), nullable=True),
        sa.Column("run_id", sa.String(length=64), nullable=True),
        sa.Column("response", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("uid", "thread_id", "idempotency_key", name="uq_agent_input_receipt_scope"),
    )

    op.create_table(
        "cooperation_event",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), autoincrement=True, nullable=False),
        sa.Column("uid", sa.String(length=64), nullable=False),
        sa.Column("sender_thread_id", sa.String(length=64), nullable=False),
        sa.Column("recipient_thread_id", sa.String(length=64), nullable=True),
        sa.Column("turn_id", sa.String(length=64), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("event_key", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "(kind = 'message' AND recipient_thread_id IS NOT NULL AND content IS NOT NULL AND status IS NULL) OR (kind = 'turn_status' AND recipient_thread_id IS NULL AND content IS NULL AND status IS NOT NULL)",
            name="ck_cooperation_event_payload",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("uid", "sender_thread_id", "event_key", name="uq_cooperation_event_sender_key"),
        sqlite_autoincrement=True,
    )
    op.create_index(
        "ix_cooperation_event_recipient", "cooperation_event", ["uid", "recipient_thread_id", "id"], unique=False
    )
    op.create_index("ix_cooperation_event_sender", "cooperation_event", ["uid", "sender_thread_id", "id"], unique=False)

    op.create_table(
        "cooperation_settings",
        sa.Column("id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("max_cooperation_depth", sa.Integer(), nullable=False),
        sa.Column("max_cooperation_concurrency", sa.Integer(), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_cooperation_settings_singleton"),
        sa.CheckConstraint("max_cooperation_concurrency >= 1", name="ck_cooperation_settings_concurrency"),
        sa.CheckConstraint("max_cooperation_depth >= 0", name="ck_cooperation_settings_depth"),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "department",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=50), nullable=False),
        sa.Column("description", sa.String(length=255), server_default="", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )

    op.create_table(
        "docker_sandbox",
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("generation", sa.String(length=32), nullable=False),
        sa.Column("container_id", sa.String(length=64), nullable=False),
        sa.Column("owner", sa.String(length=128), nullable=False),
        sa.Column("cleanup_requested", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.PrimaryKeyConstraint("run_id"),
        sa.UniqueConstraint("container_id"),
        sa.UniqueConstraint("generation"),
    )

    op.create_table(
        "knowledge_cleanup",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("wait_for_token", sa.String(length=32), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_knowledge_cleanup_available_at"), "knowledge_cleanup", ["available_at"], unique=False)

    op.create_table(
        "model_provider",
        sa.Column("provider_id", sa.String(length=64), nullable=False, comment="模型供应商唯一标识"),
        sa.Column("name", sa.String(length=255), nullable=False, comment="供应商展示名称"),
        sa.Column("base_url", sa.Text(), nullable=False, comment="Chat 接口基础地址"),
        sa.Column("embedding_base_url", sa.Text(), server_default="", nullable=False, comment="Embedding 接口基础地址"),
        sa.Column("rerank_base_url", sa.Text(), server_default="", nullable=False, comment="Rerank 接口基础地址"),
        sa.Column(
            "protocol",
            sa.String(length=32),
            nullable=False,
            comment="模型协议类型（openai_compatible/anthropic/gemini）",
        ),
        sa.Column("api_key", sa.String(), nullable=False, comment="API 密钥"),
        sa.Column(
            "api_key_env", sa.String(length=128), server_default="", nullable=False, comment="API 密钥环境变量名"
        ),
        sa.Column("extra_headers", sa.JSON(), nullable=False, comment="附加请求头配置"),
        sa.Column(
            "is_enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False, comment="是否启用该供应商"
        ),
        sa.Column("enabled_models", sa.JSON(), nullable=False, comment="已启用的模型清单（含分类与能力）"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="更新时间",
        ),
        sa.PrimaryKeyConstraint("provider_id"),
    )

    op.create_table(
        "project",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.String(length=64), nullable=False),
        sa.Column("uid", sa.String(length=64), nullable=False),
        sa.Column("selection_status", sa.String(length=16), server_default="selectable", nullable=False),
        sa.Column("managed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "workdir_path", sa.String(length=1024), nullable=True, comment="个人工作区内的相对目录，空值保留旧工作区"
        ),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("pinned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_project_project_id"), "project", ["project_id"], unique=True)
    op.create_index(op.f("ix_project_uid"), "project", ["uid"], unique=False)
    op.create_index(
        "ix_project_user_list", "project", ["uid", "deleted_at", "pinned_at", "updated_at", "id"], unique=False
    )

    op.create_table(
        "user",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False, comment="用户自增ID"),
        sa.Column("email", sa.String(length=255), nullable=False, comment="登录邮箱"),
        sa.Column("uid", sa.String(), nullable=False, comment="登录标识"),
        sa.Column("password_hash", sa.String(length=255), nullable=False, comment="密码哈希"),
        sa.Column("is_app_user", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, comment="是否启用"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="更新时间",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_user_email"), "user", ["email"], unique=True)
    op.create_index(op.f("ix_user_uid"), "user", ["uid"], unique=True)

    op.create_table(
        "web_search_settings",
        sa.Column("id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("search", sa.String(length=16), nullable=True),
        sa.Column("fetch", sa.String(length=16), nullable=True),
        sa.Column("tavily_ciphertext", sa.Text(), nullable=True),
        sa.Column("deepseek_ciphertext", sa.Text(), nullable=True),
        sa.Column("doubao_ciphertext", sa.Text(), nullable=True),
        sa.CheckConstraint("search IN ('tavily', 'deepseek', 'doubao')", name="ck_web_search_provider"),
        sa.CheckConstraint("\"fetch\" IN ('tavily', 'deepseek')", name="ck_web_fetch_provider"),
        sa.CheckConstraint("id = 1", name="ck_web_search_singleton"),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "agent_environment",
        sa.Column("uid", sa.String(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("variables", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["uid"], ["user.uid"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("uid"),
    )

    op.create_table(
        "agent_schedule",
        sa.Column("schedule_id", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=True),
        sa.Column("create_key", sa.String(length=36), nullable=True),
        sa.Column("create_signature", sa.String(length=64), nullable=True),
        sa.Column("uid", sa.String(length=128), nullable=False),
        sa.Column("thread_id", sa.String(length=64), nullable=False),
        sa.Column("agent_id", sa.String(length=128), nullable=False),
        sa.Column("query", sa.Text(), nullable=False),
        sa.Column("model_spec", sa.String(length=512), nullable=True),
        sa.Column("next_fire_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("interval_minutes", sa.Integer(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("last_fire_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_request_id", sa.String(length=128), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["uid"], ["user.uid"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("schedule_id"),
    )
    op.create_index("ix_agent_schedule_due", "agent_schedule", ["enabled", "next_fire_at"], unique=False)
    op.create_index(op.f("ix_agent_schedule_uid"), "agent_schedule", ["uid"], unique=False)
    op.create_index("uq_agent_schedule_create_key", "agent_schedule", ["uid", "create_key"], unique=True)

    op.create_table(
        "agent_session",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False, comment="会话表主键"),
        sa.Column("uid", sa.String(length=64), nullable=False, comment="uid"),
        sa.Column("thread_id", sa.String(length=64), nullable=False, comment="会话的thread_id"),
        sa.Column("agent_id", sa.String(length=64), nullable=False, comment="当前会话绑定的agent"),
        sa.Column("title", sa.String(length=255), nullable=False, comment="会话标题"),
        sa.Column(
            "workdir_path", sa.String(length=1024), nullable=True, comment="个人工作区内的相对目录，空值保留旧工作区"
        ),
        sa.Column("project_id", sa.String(length=64), nullable=True),
        sa.Column("tree_root_thread_id", sa.String(length=64), nullable=True),
        sa.Column("cooperation_stopped", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("queue_paused", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("cooperation_name", sa.String(length=64), nullable=True),
        sa.Column("cooperation_path", sa.String(length=1024), nullable=True),
        sa.Column("config_snapshot", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("pinned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("agent_session_metadata", sa.JSON(), nullable=False, comment="会话元数据"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="更新时间",
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True, comment="软删除时间"),
        sa.ForeignKeyConstraint(["project_id"], ["project.project_id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_agent_session_agent_id"), "agent_session", ["agent_id"], unique=False)
    op.create_index(op.f("ix_agent_session_project_id"), "agent_session", ["project_id"], unique=False)
    op.create_index(
        "ix_agent_session_project_list",
        "agent_session",
        ["uid", "deleted_at", "project_id", "pinned_at", "updated_at", "id"],
        unique=False,
    )
    op.create_index(op.f("ix_agent_session_thread_id"), "agent_session", ["thread_id"], unique=True)
    op.create_index(
        "ix_agent_session_thread_list", "agent_session", ["uid", "deleted_at", "updated_at", "id"], unique=False
    )
    op.create_index(op.f("ix_agent_session_uid"), "agent_session", ["uid"], unique=False)
    op.create_index(
        "uq_agent_session_tree_path",
        "agent_session",
        ["uid", "tree_root_thread_id", "cooperation_path"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.create_table(
        "api_application",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("owner_uid", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("agent_id", sa.String(length=64), nullable=False),
        sa.Column("model_spec", sa.String(length=256), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["owner_uid"],
            ["user.uid"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_uid", "name", name="uq_api_application_owner_name"),
    )

    op.create_table(
        "attachment",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False, comment="附件ID"),
        sa.Column("file_id", sa.String(length=36), nullable=False, comment="附件业务标识"),
        sa.Column("user_id", sa.Integer(), nullable=False, comment="所属用户ID"),
        sa.Column("file_name", sa.String(length=255), nullable=False, comment="文件名"),
        sa.Column("content_type", sa.String(length=128), nullable=False, comment="文件 MIME 类型"),
        sa.Column("file_size", sa.Integer(), nullable=False, comment="文件字节数"),
        sa.Column("object_name", sa.String(length=1024), nullable=False, comment="当前 RustFS 对象名"),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True, comment="删除时间"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="更新时间",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("file_id", name="uq_attachment_file_id"),
    )
    op.create_index("ix_attachment_user_library", "attachment", ["user_id", "deleted_at", "id"], unique=False)

    op.create_table(
        "docker_command",
        sa.Column("command_id", sa.String(length=32), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("deadline", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cancel_requested", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["docker_sandbox.run_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("command_id"),
    )
    op.create_index(op.f("ix_docker_command_run_id"), "docker_command", ["run_id"], unique=False)

    op.create_table(
        "knowledge",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False, comment="知识库ID"),
        sa.Column("uid", sa.Integer(), nullable=False, comment="用户ID"),
        sa.Column("kind", sa.String(length=32), nullable=False, comment="知识库类型"),
        sa.Column("title", sa.String(length=255), nullable=False, comment="标题"),
        sa.Column("summary", sa.Text(), nullable=False, comment="摘要"),
        sa.Column("content_text", sa.Text(), nullable=True, comment="文本内容"),
        sa.Column("knowlege_file_name", sa.String(length=512), nullable=True, comment="文件名"),
        sa.Column("knowlege_file_name_og", sa.String(length=512), nullable=True, comment="原始文件名"),
        sa.Column("knowlege_file_path", sa.String(length=1024), nullable=True, comment="原始文件RustFS路径"),
        sa.Column("knowlege_file_minio_url", sa.String(length=1024), nullable=True, comment="原始文件RustFS URL"),
        sa.Column("knowlege_markdown", sa.String(length=1024), nullable=True, comment="解析后Markdown文件路径"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="更新时间",
        ),
        sa.ForeignKeyConstraint(["uid"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "knowledge_base",
        sa.Column("kb_id", sa.String(length=128), nullable=False, comment="知识库业务标识"),
        sa.Column("uid", sa.String(length=128), nullable=False, comment="所属用户"),
        sa.Column("name", sa.String(length=255), nullable=False, comment="知识库名称"),
        sa.Column("description", sa.Text(), nullable=False, comment="知识库描述"),
        sa.Column("settings", sa.JSON(), server_default="{}", nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, comment="知识库状态"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="更新时间",
        ),
        sa.ForeignKeyConstraint(["uid"], ["user.uid"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("kb_id"),
    )
    op.create_index(op.f("ix_knowledge_base_status"), "knowledge_base", ["status"], unique=False)
    op.create_index(op.f("ix_knowledge_base_uid"), "knowledge_base", ["uid"], unique=False)
    op.create_index("uq_knowledge_base_owner_name", "knowledge_base", ["uid", "name"], unique=True)

    op.create_table(
        "knowledge_identity",
        sa.Column("uid", sa.String(length=128), nullable=False),
        sa.Column("role", sa.String(length=16), server_default="user", nullable=False),
        sa.Column("department_id", sa.Integer(), nullable=True),
        sa.Column("is_department_admin", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.CheckConstraint("role IN ('user', 'admin', 'superadmin')", name="ck_knowledge_role"),
        sa.CheckConstraint("NOT is_department_admin OR department_id IS NOT NULL", name="ck_department_admin"),
        sa.ForeignKeyConstraint(
            ["department_id"], ["department.id"], name="fk_knowledge_identity_department", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["uid"], ["user.uid"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("uid"),
    )
    op.create_index(op.f("ix_knowledge_identity_department_id"), "knowledge_identity", ["department_id"], unique=False)

    op.create_table(
        "personal_api_key",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("uid", sa.String(), nullable=False),
        sa.Column("request_id", sa.String(length=36), nullable=False),
        sa.Column("password_version", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("key_hash", sa.String(length=64), nullable=False),
        sa.Column("key_prefix", sa.String(length=12), nullable=False),
        sa.Column("access_level", sa.String(length=16), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("access_level IN ('agents', 'knowledge')", name="ck_personal_api_key_access"),
        sa.ForeignKeyConstraint(["uid"], ["user.uid"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key_hash"),
        sa.UniqueConstraint("uid", "request_id", name="uq_personal_api_key_request"),
    )

    op.create_table(
        "personal_mcp",
        sa.Column("uid", sa.String(), nullable=False),
        sa.Column("slug", sa.String(length=20), nullable=False),
        sa.Column("revision", sa.String(length=32), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("encrypted", sa.Text(), nullable=False),
        sa.Column("credential_set", sa.Boolean(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("tools", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["uid"], ["user.uid"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("uid", "slug"),
    )

    op.create_table(
        "sandbox_operation",
        sa.Column("uid", sa.String(), nullable=False),
        sa.Column("request_id", sa.String(length=32), nullable=False),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column("generation", sa.String(length=64), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("claimed", sa.Boolean(), nullable=False),
        sa.Column("result", sa.JSON(none_as_null=True), nullable=True),
        sa.ForeignKeyConstraint(["uid"], ["user.uid"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("uid"),
    )
    op.create_index(op.f("ix_sandbox_operation_expires_at"), "sandbox_operation", ["expires_at"], unique=False)

    op.create_table(
        "sandbox_settings",
        sa.Column("uid", sa.String(), nullable=False),
        sa.Column("execute_seconds", sa.Integer(), nullable=False),
        sa.Column("idle_seconds", sa.Integer(), nullable=True),
        sa.CheckConstraint("execute_seconds > 0", name="ck_sandbox_execute_positive"),
        sa.CheckConstraint(
            "idle_seconds IS NULL OR idle_seconds > execute_seconds + 10", name="ck_sandbox_idle_margin"
        ),
        sa.ForeignKeyConstraint(["uid"], ["user.uid"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("uid"),
    )

    op.create_table(
        "skill",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False, comment="技能ID"),
        sa.Column("uid", sa.String(length=64), nullable=True, comment="创建用户ID"),
        sa.Column("slug", sa.String(length=128), nullable=False, comment="URL 友好的稳定标识"),
        sa.Column("name", sa.String(length=128), nullable=False, comment="技能名称"),
        sa.Column("skill_type", sa.String(length=32), nullable=False, comment="技能类型"),
        sa.Column("description", sa.Text(), nullable=False, comment="技能描述"),
        sa.Column("instruction", sa.Text(), nullable=False, comment="技能说明"),
        sa.Column("skill_assets", sa.JSON(), nullable=False, comment="示例、规则、模板等技能资产"),
        sa.Column("visibility", sa.String(length=16), nullable=False, comment="private 个人，shared 共享"),
        sa.Column("source_type", sa.String(length=32), server_default="upload", nullable=False),
        sa.Column("version", sa.String(length=64), nullable=True, comment="包声明的版本"),
        sa.Column("content_hash", sa.String(length=64), nullable=True, comment="完整文件树 SHA256"),
        sa.Column("revision", sa.String(length=32), nullable=False, comment="写入校验令牌"),
        sa.Column("share_config", sa.JSON(), server_default="{}", nullable=False, comment="共享读取用户范围"),
        sa.Column("enabled", sa.Boolean(), nullable=False, comment="是否启用"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="更新时间",
        ),
        sa.Column("created_by", sa.String(length=64), nullable=True, comment="skill创建记录"),
        sa.Column("updated_by", sa.String(length=64), nullable=True, comment="skill修改记录"),
        sa.ForeignKeyConstraint(["uid"], ["user.uid"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_skill_slug"), "skill", ["slug"], unique=True)

    op.create_table(
        "skill_install_draft",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("uid", sa.String(length=64), nullable=False),
        sa.Column("instruction", sa.Text(), nullable=False),
        sa.Column("skill_assets", sa.JSON(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["uid"], ["user.uid"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_skill_install_draft_expires_at"), "skill_install_draft", ["expires_at"], unique=False)
    op.create_index(op.f("ix_skill_install_draft_uid"), "skill_install_draft", ["uid"], unique=False)

    op.create_table(
        "user_memory",
        sa.Column("uid", sa.String(), nullable=False),
        sa.Column("enable_memory", sa.Boolean(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["uid"], ["user.uid"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("uid"),
    )

    op.create_table(
        "agent_schedule_occurrence",
        sa.Column("occurrence_id", sa.String(length=36), nullable=False),
        sa.Column("schedule_id", sa.String(length=32), nullable=False),
        sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=False),
        sa.Column("trigger", sa.String(length=16), server_default="scheduled", nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "status IN ('dispatching', 'submitted', 'skipped', 'cancelled', 'failed')",
            name="ck_agent_schedule_occurrence_status",
        ),
        sa.ForeignKeyConstraint(["schedule_id"], ["agent_schedule.schedule_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("occurrence_id"),
        sa.UniqueConstraint("schedule_id", "scheduled_for", name="uq_agent_schedule_occurrence_due"),
    )
    op.create_index(
        "ix_agent_schedule_recovery",
        "agent_schedule_occurrence",
        ["status", "updated_at", "occurrence_id"],
        unique=False,
    )

    op.create_table(
        "agent_turn",
        sa.Column("id", sa.String(length=64), nullable=False, comment="轮次ID"),
        sa.Column("agent_session_id", sa.Integer(), nullable=False, comment="所属会话ID"),
        sa.Column("status", sa.String(length=32), server_default="running", nullable=False, comment="整轮任务状态"),
        sa.Column("current_run_id", sa.String(length=64), nullable=True, comment="当前执行段"),
        sa.Column("result_run_id", sa.String(length=64), nullable=True, comment="产生最终回答的执行段"),
        sa.Column("waitpoint", sa.JSON(none_as_null=True), nullable=True, comment="当前等待点及其所属 Run"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="创建时间",
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True, comment="结束时间"),
        sa.CheckConstraint(
            "(status IN ('running', 'waiting', 'cancel_requested') AND finished_at IS NULL) OR (status IN ('completed', 'failed', 'cancelled') AND finished_at IS NOT NULL)",
            name="ck_agent_turn_status_finished",
        ),
        sa.CheckConstraint(
            "result_run_id IS NULL OR (status = 'completed' AND current_run_id IS NOT NULL AND result_run_id = current_run_id)",
            name="ck_agent_turn_result_current",
        ),
        sa.CheckConstraint("finished_at >= created_at", name="ck_agent_turn_time_order"),
        sa.ForeignKeyConstraint(
            ["agent_session_id"], ["agent_session.id"], name="fk_agent_turn_session", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "agent_session_id", name="uq_agent_turn_id_session"),
    )
    op.create_index(
        "ix_agent_turn_session_history",
        "agent_turn",
        ["agent_session_id", sa.literal_column("created_at DESC"), sa.literal_column("id DESC")],
        unique=False,
    )
    op.create_index(
        "uq_agent_turn_one_open_per_session",
        "agent_turn",
        ["agent_session_id"],
        unique=True,
        postgresql_where=sa.text("finished_at IS NULL"),
    )

    op.create_table(
        "api_app_key",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("app_id", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("digest", sa.String(length=64), nullable=False),
        sa.Column("suffix", sa.String(length=6), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["app_id"],
            ["api_application.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("digest"),
    )
    op.create_index(op.f("ix_api_app_key_app_id"), "api_app_key", ["app_id"], unique=False)

    op.create_table(
        "api_app_user",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("app_id", sa.String(length=32), nullable=False),
        sa.Column("external_id", sa.String(length=128), nullable=False),
        sa.Column("uid", sa.String(length=64), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["app_id"],
            ["api_application.id"],
        ),
        sa.ForeignKeyConstraint(
            ["uid"],
            ["user.uid"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("app_id", "external_id", name="uq_api_app_user_external"),
        sa.UniqueConstraint("uid"),
    )

    op.create_table(
        "knowledge_dataset",
        sa.Column("dataset_id", sa.String(length=32), nullable=False),
        sa.Column("kb_id", sa.String(length=128), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("items", sa.JSON(), nullable=False),
        sa.Column("generation_params", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["kb_id"], ["knowledge_base.kb_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("dataset_id"),
    )
    op.create_index(op.f("ix_knowledge_dataset_kb_id"), "knowledge_dataset", ["kb_id"], unique=False)

    op.create_table(
        "knowledge_embedding_binding",
        sa.Column("uid", sa.String(length=128), nullable=False),
        sa.Column("kb_id", sa.String(length=128), nullable=False),
        sa.Column("collection_name", sa.String(length=64), nullable=False),
        sa.Column("embedding_model_spec", sa.String(length=255), nullable=False),
        sa.Column("embedding_dimension", sa.Integer(), nullable=False),
        sa.Column("embedding_batch_size", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["kb_id"], ["knowledge_base.kb_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["uid"], ["user.uid"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("uid", "kb_id"),
    )

    op.create_table(
        "knowledge_folder",
        sa.Column("folder_id", sa.String(length=64), nullable=False),
        sa.Column("kb_id", sa.String(length=128), nullable=False),
        sa.Column("parent_id", sa.String(length=64), nullable=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.ForeignKeyConstraint(["kb_id"], ["knowledge_base.kb_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["parent_id"], ["knowledge_folder.folder_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("folder_id"),
    )
    op.create_index(op.f("ix_knowledge_folder_kb_id"), "knowledge_folder", ["kb_id"], unique=False)
    op.create_index(
        "uq_knowledge_folder_sibling",
        "knowledge_folder",
        ["kb_id", sa.literal_column("coalesce(parent_id, '')"), "name"],
        unique=True,
    )

    op.create_table(
        "knowledge_import",
        sa.Column("uid", sa.String(length=128), nullable=False),
        sa.Column("import_id", sa.String(length=128), nullable=False),
        sa.Column("kb_id", sa.String(length=128), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("response", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["kb_id"], ["knowledge_base.kb_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("uid", "import_id"),
    )
    op.create_index(op.f("ix_knowledge_import_kb_id"), "knowledge_import", ["kb_id"], unique=False)

    op.create_table(
        "knowledge_mcp_key",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("kb_id", sa.String(length=128), nullable=False),
        sa.Column("uid", sa.String(length=128), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("prefix", sa.String(length=16), nullable=False),
        sa.Column("digest", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["kb_id"], ["knowledge_base.kb_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["uid"], ["user.uid"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("digest"),
    )
    op.create_index(op.f("ix_knowledge_mcp_key_kb_id"), "knowledge_mcp_key", ["kb_id"], unique=False)

    op.create_table(
        "knowledge_stage",
        sa.Column("stage_id", sa.String(length=32), nullable=False),
        sa.Column("kb_id", sa.String(length=128), nullable=True),
        sa.Column("uid", sa.String(length=128), nullable=False),
        sa.Column("filename", sa.String(length=512), nullable=False),
        sa.Column("content_type", sa.String(length=128), nullable=False),
        sa.Column("digest", sa.String(length=64), nullable=False),
        sa.Column("object_name", sa.String(length=1024), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["kb_id"], ["knowledge_base.kb_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("stage_id"),
    )
    op.create_index(op.f("ix_knowledge_stage_expires_at"), "knowledge_stage", ["expires_at"], unique=False)
    op.create_index(op.f("ix_knowledge_stage_kb_id"), "knowledge_stage", ["kb_id"], unique=False)

    op.create_table(
        "knowledge_task",
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("kb_id", sa.String(length=128), nullable=False),
        sa.Column("uid", sa.String(length=128), nullable=False),
        sa.Column("operation", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("results", sa.JSON(), nullable=False),
        sa.Column("report", sa.JSON(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stage", sa.String(length=32), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_token", sa.String(length=32), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("cancel_requested", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.ForeignKeyConstraint(["kb_id"], ["knowledge_base.kb_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["uid"], ["user.uid"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("task_id"),
    )
    op.create_index(
        "ix_knowledge_task_dispatch", "knowledge_task", ["status", "lease_expires_at", "created_at"], unique=False
    )
    op.create_index(op.f("ix_knowledge_task_kb_id"), "knowledge_task", ["kb_id"], unique=False)
    op.create_index("ix_knowledge_task_owner", "knowledge_task", ["uid", "created_at", "task_id"], unique=False)
    op.create_index(op.f("ix_knowledge_task_uid"), "knowledge_task", ["uid"], unique=False)

    op.create_table(
        "skill_agent",
        sa.Column("skill_id", sa.Integer(), nullable=False),
        sa.Column("agent_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["agent_id"], ["agent.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["skill_id"], ["skill.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("skill_id", "agent_id"),
    )
    op.create_index(op.f("ix_skill_agent_agent_id"), "skill_agent", ["agent_id"], unique=False)

    op.create_table(
        "skill_version",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("skill_id", sa.Integer(), nullable=False),
        sa.Column("version", sa.String(length=32), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("instruction", sa.Text(), nullable=False),
        sa.Column("skill_assets", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["skill_id"], ["skill.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("skill_id", "content_hash", name="uq_skill_version_content_hash"),
        sa.UniqueConstraint("skill_id", "version", name="uq_skill_version_version"),
    )

    op.create_table(
        "agent_run",
        sa.Column("id", sa.String(length=64), nullable=False, comment="运行ID"),
        sa.Column("turn_id", sa.String(length=64), nullable=True, comment="所属轮次ID"),
        sa.Column("thread_id", sa.String(length=64), nullable=False, comment="会话ID"),
        sa.Column("agent_session_id", sa.Integer(), nullable=False, comment="会话ID"),
        sa.Column("uid", sa.String(length=64), nullable=False, comment="运行发生时的用户归属快照"),
        sa.Column("agent_id", sa.String(length=128), nullable=False, comment="智能体ID"),
        sa.Column(
            "run_type",
            sa.String(length=32),
            server_default="chat",
            nullable=False,
            comment="运行类型 chat, subagent, resume",
        ),
        sa.Column(
            "agent_status",
            sa.String(length=32),
            nullable=False,
            comment="运行状态 pending, running, cancel_requested, interrupted, yielded, completed, failed, cancelled",
        ),
        sa.Column(
            "runtime_cleanup_pending",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
            comment="等待沙箱服务确认本次执行资源已释放",
        ),
        sa.Column(
            "checkpoint_cleanup_pending",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
            comment="等待 Worker 修复未完成的工具调用",
        ),
        sa.Column("worker_id", sa.String(length=128), nullable=True, comment="当前执行Worker标识"),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True, comment="最近一次租约续期时间"),
        sa.Column(
            "lease_expires_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="租约到期时间，过期后由 Worker 收敛为终态",
        ),
        sa.Column("trigger_message_id", sa.Integer(), nullable=True, comment="Input message ID"),
        sa.Column("output_message_id", sa.Integer(), nullable=True, comment="Output message ID"),
        sa.Column("request_id", sa.String(length=128), nullable=True, comment="请求ID"),
        sa.Column("created_by_run_id", sa.String(length=64), nullable=True, comment="创建当前 Run 的来源 Run ID"),
        sa.Column("run_metadata", sa.JSON(), server_default="{}", nullable=False, comment="单次运行元数据"),
        sa.Column("error", sa.Text(), nullable=True, comment="错误信息"),
        sa.Column("error_type", sa.String(length=64), nullable=True, comment="错误信息类型"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True, comment="开始时间"),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True, comment="结束时间"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="更新时间",
        ),
        sa.ForeignKeyConstraint(["agent_session_id"], ["agent_session.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["turn_id", "agent_session_id"], ["agent_turn.id", "agent_turn.agent_session_id"], name="fk_agent_run_turn"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("turn_id", "id", name="uq_agent_run_turn_id"),
    )
    op.create_index(
        "ix_agent_run_agent_session_status", "agent_run", ["agent_session_id", "agent_status"], unique=False
    )
    op.create_index(
        "ix_agent_run_checkpoint_pending_thread",
        "agent_run",
        ["thread_id"],
        unique=False,
        postgresql_where=sa.text("checkpoint_cleanup_pending IS TRUE"),
    )
    op.create_index(
        "ix_agent_run_cleanup_pending_thread",
        "agent_run",
        ["thread_id"],
        unique=False,
        postgresql_where=sa.text("runtime_cleanup_pending IS TRUE"),
    )
    op.create_index(op.f("ix_agent_run_created_by_run_id"), "agent_run", ["created_by_run_id"], unique=False)
    op.create_index("ix_agent_run_lease", "agent_run", ["agent_status", "lease_expires_at"], unique=False)
    op.create_index(op.f("ix_agent_run_request_id"), "agent_run", ["request_id"], unique=True)
    op.create_index(op.f("ix_agent_run_run_type"), "agent_run", ["run_type"], unique=False)
    op.create_index(op.f("ix_agent_run_thread_id"), "agent_run", ["thread_id"], unique=False)
    op.create_index("ix_agent_run_turn_status", "agent_run", ["turn_id", "agent_status"], unique=False)
    op.create_index(
        "uq_agent_run_one_executing_per_thread",
        "agent_run",
        ["thread_id"],
        unique=True,
        postgresql_where=sa.text("agent_status IN ('pending', 'running', 'cancel_requested')"),
    )

    op.create_table(
        "knowledge_file",
        sa.Column("file_id", sa.String(length=64), nullable=False, comment="文件业务标识"),
        sa.Column("kb_id", sa.String(length=128), nullable=False, comment="所属知识库"),
        sa.Column("folder_id", sa.String(length=64), nullable=True),
        sa.Column("original_file_name", sa.String(length=512), nullable=False, comment="原始文件名"),
        sa.Column("original_object_name", sa.String(length=1024), nullable=False, comment="原文件 RustFS 对象名"),
        sa.Column("markdown_object_name", sa.String(length=1024), nullable=True, comment="解析后 Markdown 对象名"),
        sa.Column("content_type", sa.String(length=128), nullable=False, comment="原文件 MIME 类型"),
        sa.Column("file_size", sa.Integer(), nullable=False, comment="原文件字节数"),
        sa.Column(
            "status", sa.String(length=32), nullable=False, comment="uploaded/parsing/parsed/indexing/indexed/failed"
        ),
        sa.Column("error_message", sa.Text(), nullable=True, comment="最近一次处理错误"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="更新时间",
        ),
        sa.Column("processing_params", sa.JSON(), server_default="{}", nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=True),
        sa.Column("markdown_revision", sa.Integer(), server_default="0", nullable=False),
        sa.Column("processing_task_id", sa.String(length=64), nullable=True),
        sa.Column("index_generation", sa.String(length=32), nullable=True, comment="已发布的分块代次，旧索引为空"),
        sa.ForeignKeyConstraint(["folder_id"], ["knowledge_folder.folder_id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["kb_id"], ["knowledge_base.kb_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("file_id"),
        sa.UniqueConstraint("original_object_name"),
    )
    op.create_index(op.f("ix_knowledge_file_folder_id"), "knowledge_file", ["folder_id"], unique=False)
    op.create_index(op.f("ix_knowledge_file_kb_id"), "knowledge_file", ["kb_id"], unique=False)
    op.create_index(op.f("ix_knowledge_file_status"), "knowledge_file", ["status"], unique=False)
    op.create_index(
        "uq_knowledge_file_sibling",
        "knowledge_file",
        ["kb_id", sa.literal_column("coalesce(folder_id, '')"), "original_file_name"],
        unique=True,
    )

    op.create_table(
        "agent_run_execution",
        sa.Column("id", sa.String(length=64), nullable=False, comment="执行记录ID"),
        sa.Column("run_id", sa.String(length=64), nullable=False, comment="所属Run ID"),
        sa.Column("execution_no", sa.Integer(), nullable=False, comment="Run内执行序号，从1递增"),
        sa.Column("worker_id", sa.String(length=128), nullable=False, comment="执行Worker标识"),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            comment="执行状态 running/completed/failed/cancelled/interrupted/yielded/suspended/retry_released/lease_expired/orphaned",
        ),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="开始时间",
        ),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True, comment="本 execution 最近一次续租时间"),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True, comment="本 execution 租约到期时间"),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True, comment="结束时间"),
        sa.Column("error", sa.Text(), nullable=True, comment="错误信息"),
        sa.Column("error_type", sa.String(length=64), nullable=True, comment="错误信息类型"),
        sa.ForeignKeyConstraint(["run_id"], ["agent_run.id"], name="fk_agent_run_execution_run", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", "execution_no", name="uq_agent_run_execution_run_no"),
    )
    op.create_index("ix_agent_run_execution_run_alive", "agent_run_execution", ["run_id", "finished_at"], unique=False)
    op.create_index(
        "uq_agent_run_execution_one_open",
        "agent_run_execution",
        ["run_id"],
        unique=True,
        postgresql_where=sa.text("finished_at IS NULL"),
    )

    op.create_table(
        "agent_session_relation",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False, comment="子代理会话关系ID"),
        sa.Column("uid", sa.String(length=64), nullable=False, comment="关系所属用户"),
        sa.Column("parent_agent_session_id", sa.Integer(), nullable=False, comment="父 Agent 会话ID"),
        sa.Column("child_agent_session_id", sa.Integer(), nullable=False, comment="子 Agent 会话ID"),
        sa.Column("created_by_run_id", sa.String(length=64), nullable=False, comment="创建关系的父 Agent Run ID"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="关系创建时间",
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True, comment="关系解除时间"),
        sa.CheckConstraint(
            "parent_agent_session_id <> child_agent_session_id", name="ck_subagent_session_relation_not_self"
        ),
        sa.ForeignKeyConstraint(["child_agent_session_id"], ["agent_session.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by_run_id"], ["agent_run.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["parent_agent_session_id"], ["agent_session.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_subagent_session_relation_active_parent",
        "agent_session_relation",
        ["uid", "parent_agent_session_id"],
        unique=False,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_subagent_session_relation_active_child",
        "agent_session_relation",
        ["child_agent_session_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.create_table(
        "knowledge_chunk",
        sa.Column("chunk_id", sa.String(length=100), nullable=False),
        sa.Column("file_id", sa.String(length=64), nullable=False),
        sa.Column("kb_id", sa.String(length=128), nullable=False),
        sa.Column("generation", sa.String(length=64), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("location", sa.JSON(), nullable=False),
        sa.Column("extraction", sa.JSON(), nullable=True),
        sa.Column("extraction_error", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["file_id"], ["knowledge_file.file_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["kb_id"], ["knowledge_base.kb_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("chunk_id"),
        sa.UniqueConstraint("file_id", "chunk_index", name="uq_knowledge_chunk_order"),
    )
    op.create_index(op.f("ix_knowledge_chunk_kb_id"), "knowledge_chunk", ["kb_id"], unique=False)

    op.create_table(
        "message",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False, comment="消息ID"),
        sa.Column("agent_session_id", sa.Integer(), nullable=False, comment="会话ID"),
        sa.Column("agent_run_id", sa.String(length=64), nullable=True, comment="运行ID"),
        sa.Column("role", sa.String(length=16), nullable=False, comment="消息角色"),
        sa.Column("content", sa.Text(), nullable=False, comment="文本消息内容"),
        sa.Column("image_content", sa.Text(), nullable=True, comment="图像消息内容"),
        sa.Column("msg_metadata", sa.JSON(), server_default="{}", nullable=False, comment="单次输入消息元数据"),
        sa.Column("status", sa.String(length=16), nullable=False, comment="消息状态，是刚开始，还是执行中还是结束啥的"),
        sa.Column("sequence", sa.BigInteger(), nullable=True, comment="同一会话内的稳定展示顺序"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True, comment="观察到的开始时间"),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True, comment="观察到的结束时间"),
        sa.Column("duration_ms", sa.BigInteger(), nullable=True, comment="单调时钟计算的操作耗时"),
        sa.Column(
            "execution_status", sa.String(length=32), nullable=True, comment="running/completed/failed/interrupted"
        ),
        sa.Column("operation_id", sa.String(length=128), nullable=True, comment="同一 Run 内的 Model/Tool 稳定来源键"),
        sa.Column("usage", sa.JSON(), nullable=True, comment="Provider 返回的单次可靠 usage"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="更新时间",
        ),
        sa.Column("message_type", sa.String(length=30), nullable=True, comment="消息类型，是普通文本还是工具调用"),
        sa.Column("request_id", sa.String(length=64), nullable=True, comment="Request ID for idempotency"),
        sa.ForeignKeyConstraint(["agent_run_id"], ["agent_run.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["agent_session_id"], ["agent_session.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_message_agent_session_id_id", "message", ["agent_session_id", "id"], unique=False)
    op.create_index(op.f("ix_message_request_id"), "message", ["request_id"], unique=False)
    op.create_index("ix_message_run_operation", "message", ["agent_run_id", "operation_id"], unique=False)

    op.create_table(
        "skill_tool_receipt",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("tool_call_id", sa.String(length=256), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("arguments", sa.JSON(), nullable=False),
        sa.Column("slug", sa.String(length=64), nullable=True),
        sa.Column("draft_id", sa.String(length=32), nullable=True),
        sa.Column("confirmed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["agent_run.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", "tool_call_id", name="uq_skill_tool_receipt_call"),
    )

    op.create_table(
        "agent_run_request",
        sa.Column("request_id", sa.String(length=128), nullable=False),
        sa.Column("uid", sa.String(length=64), nullable=False),
        sa.Column("thread_id", sa.String(length=64), nullable=False),
        sa.Column("agent_id", sa.String(length=128), nullable=False),
        sa.Column("trigger_message_id", sa.Integer(), nullable=False),
        sa.Column("agent_request_config", sa.JSON(), nullable=False, comment="首次提交时冻结的 Agent 请求配置"),
        sa.Column("dispatch_policy", sa.String(length=16), server_default="enqueue", nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default="dispatched",
            nullable=False,
            comment="请求状态 queued/dispatched/cancelled/rejected/failed",
        ),
        sa.Column("queue_seq", sa.Integer(), nullable=True),
        sa.Column("dispatched_run_id", sa.String(length=64), nullable=True, comment="已派发的 AgentRun ID"),
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True, comment="派发为 AgentRun 的时间"),
        sa.Column("error", sa.Text(), nullable=True, comment="请求失败或拒绝时的错误信息"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["dispatched_run_id"], ["agent_run.id"], name="fk_agent_run_request_dispatched_run", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["trigger_message_id"], ["message.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("request_id"),
    )
    op.create_index(
        op.f("ix_agent_run_request_dispatched_run_id"), "agent_run_request", ["dispatched_run_id"], unique=False
    )
    op.create_index(op.f("ix_agent_run_request_thread_id"), "agent_run_request", ["thread_id"], unique=False)
    op.create_index(
        "ix_agent_run_request_thread_queued",
        "agent_run_request",
        ["thread_id", "queue_seq"],
        unique=False,
        postgresql_where=sa.text("status = 'queued'"),
    )
    op.create_index(
        "uq_agent_run_request_one_queued_steer_per_thread",
        "agent_run_request",
        ["thread_id"],
        unique=True,
        postgresql_where=sa.text("status = 'queued' AND dispatch_policy = 'steer'"),
    )

    op.create_table(
        "answer_feedback",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("message_id", sa.Integer(), nullable=False),
        sa.Column("rating", sa.String(length=7), nullable=False),
        sa.Column("reason", sa.String(length=2000), nullable=False),
        sa.CheckConstraint("rating IN ('like', 'dislike')", name="ck_answer_feedback_rating"),
        sa.CheckConstraint("length(reason) <= 2000", name="ck_answer_feedback_reason"),
        sa.ForeignKeyConstraint(["message_id"], ["message.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("message_id", name="uq_answer_feedback_message"),
    )
    op.create_index("ix_answer_feedback_rating_id", "answer_feedback", ["rating", "id"], unique=False)

    op.create_table(
        "message_attachment",
        sa.Column("message_id", sa.Integer(), nullable=False),
        sa.Column("attachment_id", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["attachment_id"], ["attachment.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["message_id"], ["message.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("message_id", "attachment_id"),
        sa.UniqueConstraint("message_id", "position", name="uq_message_attachment_position"),
    )
    op.create_index("ix_message_attachment_attachment_id", "message_attachment", ["attachment_id"], unique=False)

    op.create_table(
        "tool_call",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False, comment="工具调用ID"),
        sa.Column("message_id", sa.Integer(), nullable=False, comment="消息ID"),
        sa.Column("tool_call_id", sa.String(length=255), nullable=True, comment="模型返回的工具调用ID"),
        sa.Column("tool_name", sa.String(length=255), nullable=False, comment="工具名称"),
        sa.Column("tool_arguments", sa.JSON(), nullable=False, comment="工具参数"),
        sa.Column("tool_input", sa.JSON(), nullable=True, comment="工具输入"),
        sa.Column("tool_result", sa.Text(), nullable=True, comment="工具结果"),
        sa.Column("status", sa.String(length=16), nullable=True, comment="工具执行状态"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="创建时间",
        ),
        sa.ForeignKeyConstraint(["message_id"], ["message.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )

    # Turn、Run 和消息互相引用，待三张表创建后再补齐外键。
    op.create_foreign_key(
        "fk_agent_turn_result_run",
        "agent_turn",
        "agent_run",
        ["id", "result_run_id"],
        ["turn_id", "id"],
        initially="DEFERRED",
        deferrable=True,
    )
    op.create_foreign_key(
        "fk_agent_turn_current_run",
        "agent_turn",
        "agent_run",
        ["id", "current_run_id"],
        ["turn_id", "id"],
        initially="DEFERRED",
        deferrable=True,
    )
    op.create_foreign_key(
        "agent_run_output_message_id_fkey", "agent_run", "message", ["output_message_id"], ["id"], ondelete="SET NULL"
    )
    op.execute("INSERT INTO department (name) VALUES ('默认部门')")


def downgrade() -> None:
    raise RuntimeError("初始基线不支持降级，恢复旧版本请使用数据库备份")
