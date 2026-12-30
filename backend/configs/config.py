from pathlib import Path
from typing import Any, Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

_PROJECT_ROOT = Path(__file__).resolve().parents[2]


class MilvusConfig(BaseSettings):
    """Milvus 知识库配置。"""

    model_config = SettingsConfigDict(
        env_file=str(_PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    uri: str = Field(
        default="",
        validation_alias="MILVUS_URI",
        description="Milvus 连接地址",
    )
    token: str = Field(
        default="",
        validation_alias="MILVUS_TOKEN",
        description="Milvus 访问令牌",
    )
    db_name: str = Field(
        default="",
        validation_alias="MILVUS_DB_NAME",
        description="Milvus 数据库名称",
    )


class Neo4jConfig(BaseSettings):
    """Neo4j 知识图谱配置。"""

    model_config = SettingsConfigDict(
        env_file=str(_PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    uri: str = Field(
        default="bolt://127.0.0.1:7687",
        validation_alias="NEO4J_URI",
        description="Neo4j 连接地址",
    )
    user: str = Field(
        default="neo4j",
        validation_alias="NEO4J_USER",
        description="Neo4j 用户名",
    )
    password: str = Field(
        default="password",
        validation_alias="NEO4J_PASSWORD",
        description="Neo4j 密码",
    )


class Config(BaseSettings):
    """配置管理: 环境变量 > .env > 代码默认值"""

    model_config = SettingsConfigDict(
        env_file=str(_PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ---------- 存储 ----------
    save_dir: str = Field(default="./save", description="生成产物的存储目录")
    model_location: str = Field(default="./model", description="本地模型存放目录")

    # ---------- 模型 ----------
    default_chat_model: str = Field(default="", description="新对话的默认聊天模型，格式为 provider_id:model_id")
    model_credential_key: SecretStr = Field(default=SecretStr(""), repr=False, description="模型凭据加密密钥，独立于 JWT")
    image_model: str = Field(default="dashscope:qwen-image-2.0-pro-2026-04-22", description="图片生成模型名称")

    embed_model: str = Field(
        default="",
        description="向量生成模型名称，格式为 provider_id:model_id",
    )
    embedding_batch_size: int = Field(
        default=32,
        gt=0,
        description="Embedding 单次向量化批大小",
    )
    embedding_request_timeout_seconds: float = Field(
        default=30.0,
        gt=0,
        description="Embedding 单次请求超时秒数",
    )
    rerank_model: str = Field(
        default="",
        description="重排序模型名称，格式为 provider_id:model_id",
    )
    dashscope_rerank_url: str = Field(
        default="",
        description="DashScope Rerank 完整请求地址",
    )
    rerank_request_timeout_seconds: float = Field(
        default=30.0,
        gt=0,
        description="Rerank 单次请求超时秒数",
    )
    rerank_candidate_limit: int = Field(
        default=50,
        ge=1,
        le=500,
        description="启用 Rerank 时的初召回候选数量",
    )

    # ---------- 数据库 ----------
    database_url: str = Field(default="", description="PostgreSQL 数据库连接地址")
    langgraph_database_url: str = Field(default="", description="LangGraph PostgreSQL 连接地址")
    redis_url: str = Field(default="redis://8.136.2.212:6379/0", description="Redis 连接地址")
    arq_queue_name: str = Field(default="agent-runs", description="ARQ 队列名称")
    task_timeout_seconds: int = Field(default=3600, gt=0, description="知识任务单次尝试的最长秒数")
    max_cooperation_depth: int = Field(default=2, ge=0, description="最大协作深度，根会话为第 0 层")
    max_cooperation_concurrency: int = Field(default=4, ge=1, description="同一协作树内并发执行的 Run 上限")
    arq_max_jobs: int = Field(default=64, description="ARQ worker 最大并发任务数")
    arq_job_timeout_seconds: int = Field(default=3600, gt=0, description="ARQ 单次任务执行超时秒数")
    arq_keep_result_seconds: int = Field(default=60, gt=0, description="ARQ 任务结果保留秒数")
    enable_run_queue: bool = Field(default=False, description="是否使用 ARQ/Redis 执行 agent run")
    redis_pool_max_connections: int = Field(default=20, description="Redis 连接池最大连接数")
    run_stream_poll_timeout_ms: int = Field(default=15000, description="Redis Stream 阻塞读取超时时间")
    run_stream_max_len: int = Field(default=10000, description="单个 run 事件流保留长度")

    # ---------- JWT ----------
    knowledge_mcp_allowed_hosts: str = Field(
        default="localhost,localhost:*,127.0.0.1,127.0.0.1:*,[::1],[::1]:*,api,api:*",
        description="知识库 MCP 可用 Host（逗号分隔，可指定端口或 :*）",
    )
    jwt_secret: str = Field(default="", description="JWT 签名密钥")
    jwt_algorithm: str = Field(default="HS256", description="JWT 加密算法")
    jwt_expire_minutes: int = Field(default=10080, description="Token 有效期（分钟），默认 7 天")
    admin_emails: str = Field(
        default="",
        description="以逗号分隔的平台管理员邮箱",
    )

    # ---------- RustFS ----------
    minio_endpoint: str = Field(default="", description="RustFS 服务地址")
    minio_access_key: str = Field(default="", description="RustFS Access Key")
    minio_secret_key: str = Field(default="", description="RustFS Secret Key")

    # ---------- 知识库 ----------
    milvus: MilvusConfig = Field(
        default_factory=MilvusConfig,
        description="Milvus 知识库配置",
    )
    neo4j: Neo4jConfig = Field(
        default_factory=Neo4jConfig,
        description="Neo4j 知识图谱配置",
    )

    # ---------- MySQL 只读报表 ----------
    mysql_report_source: SecretStr = Field(default=SecretStr(""), repr=False)

    # ---------- Search ----------
    tavily_api_key: str = Field(default="", repr=False, description="Tavily Web Search API Key")
    doubao_search_api_key: str = Field(default="", repr=False, description="豆包 Custom 搜索 API Key")
    search_max_concurrency: int = Field(default=4, description="并行搜索最大任务数")
    search_route_timeout_seconds: float = Field(default=8.0, description="单路搜索超时时间")
    local_reference_root: str = Field(default="", description="本地参考资料搜索根目录")

    # ---------- MCP ----------
    mcp_personal_endpoints: dict[str, dict[str, str]] = Field(
        default_factory=dict,
        description="个人 MCP 的 HTTPS 端点白名单，按地址指定 SSE 回传地址或 OAuth 公共客户端配置",
    )
    mcp_servers: dict[str, dict[str, Any]] = Field(
        default_factory=dict,
        description="MCP 服务器连接配置",
    )
    mcp_connect_timeout_seconds: float = Field(
        default=15.0,
        gt=0,
        description="MCP 服务器连接和工具发现超时时间",
    )
    mcp_tool_call_timeout_seconds: float = Field(
        default=120.0,
        gt=0,
        description="MCP 工具调用超时时间",
    )
    mcp_max_concurrency: int = Field(
        default=16,
        ge=1,
        description="单进程 MCP 工具最大并发调用数",
    )

    # ---------- Document Parser APIs ----------
    mineru_api_url: str = Field(default="", description="MinerU parsing API URL")
    mineru_api_key: str = Field(default="", description="MinerU parsing API key")
    tika_server_url: str = Field(default="", description="Apache Tika Server URL")
    paddle_ocr_api_url: str = Field(default="https://paddleocr.aistudio-app.com/api/v2/ocr/jobs", description="PaddleOCR parsing API URL")
    paddle_ocr_api_key: str = Field(default="", description="PaddleOCR parsing API key")
    unlimited_ocr_api_url: str = Field(
        default="https://aip.baidubce.com/rest/2.0/brain/online/v2/unlimited-ocr-parser/task",
        description="百度 Unlimited-OCR 任务提交接口",
    )
    unlimited_ocr_api_key: str = Field(
        default="",
        description="百度 Unlimited-OCR API Key",
    )
    unlimited_ocr_secret_key: str = Field(
        default="",
        description="百度 Unlimited-OCR Secret Key",
    )
    unlimited_ocr_poll_interval_seconds: float = Field(
        default=5.0,
        gt=0,
        description="Unlimited-OCR 任务轮询间隔",
    )
    unlimited_ocr_poll_timeout_seconds: float = Field(
        default=600.0,
        gt=0,
        description="Unlimited-OCR 任务轮询超时时间",
    )
    document_parser_api_timeout_seconds: float = Field(default=120.0, description="Document parser API request timeout")

    # ---------- Sandbox ----------
    sandbox_provider: Literal["cube", "docker"] = "docker"
    sandbox_docker_image: str = "python:3.13-slim"
    sandbox_docker_socket: str = "/var/run/docker.sock"
    sandbox_docker_host_save_dir: str = ""
    sandbox_queue_name: str = Field(default="arq:sandbox", min_length=1)
    sandbox_service_secret: SecretStr = Field(default=SecretStr(""), repr=False)
    sandbox_max_jobs: int = Field(default=4, gt=0)
    sandbox_container_max_containers: int = Field(default=32, ge=1, description="Docker 受管容器总数上限")
    sandbox_container_max_execs: int = Field(default=8, ge=1, description="单个 Docker 容器的并发命令上限")
    cube_api_url: str = Field(default="http://localhost:3000", description="CubeAPI 管理地址")
    cube_master_url: str = Field(default="http://localhost:8089", description="CubeMaster 严格节点查询地址")
    cube_node_id: str = Field(default="agent-stack-node", min_length=1, description="同机 Cubelet 的稳定节点 ID")
    cube_api_key: str = Field(default="", repr=False, description="已启用 Cube 鉴权时使用的 API key")
    cube_template_id: str = Field(default="", description="已构建完成的 Cube 模板 ID")
    cube_proxy_node_ip: str = Field(default="localhost", description="CubeProxy 连接主机")
    cube_proxy_port_http: int = Field(default=8081, ge=1, le=65535)
    cube_sandbox_domain: str = Field(default="cube.app")
    cube_host_save_dir: str = Field(default="/data/shared/agent-stack")
    cube_request_timeout_seconds: float = Field(default=330.0, gt=0)
    sandbox_idle_timeout_seconds: int = Field(default=600, gt=0)
    sandbox_execute_timeout_seconds: int = Field(default=180, gt=0)

    # ---------- Langfuse ----------
    langfuse_public_key: str = Field(default="", description="Langfuse Public Key")
    langfuse_secret_key: str = Field(default="", description="Langfuse Secret Key")
    langfuse_base_url: str = Field(default="https://us.cloud.langfuse.com", description="Langfuse 服务地址")
    langfuse_tracing_enabled: bool = Field(default=False, description="是否启用 Langfuse tracing")
    langfuse_tracing_environment: str = Field(default="development", description="Langfuse 环境")

    # ---------- API Keys ----------
    dashscope_api_key: str = Field(default="", description="阿里 DashScope API Key")
    openai_api_key: str = Field(default="", description="OpenAI API Key")
    anthropic_api_key: str = Field(default="", description="Anthropic API Key")
    gemini_api_key: str = Field(default="", description="Gemini API Key")
    deepseek_api_key: str = Field(default="", repr=False, description="DeepSeek API Key")


config = Config()
