"""管理员在部署级角色目录中新建角色或复制共享配置。"""

from typing import Annotated, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, StringConstraints, TypeAdapter
from sqlalchemy.ext.asyncio import AsyncSession

from backend.services.agent_service.buildin import get_agent_class
from backend.services.agent_service.library import AgentLibrary, discover_agents
from backend.services.agent_service.repositories import AgentRepository
from backend.services.agent_service.schemas import AgentResponse
from backend.services.extension_service.mcp.service import list_mcp_servers


class AgentSlugConflict(Exception):
    """标识已占用或预留。"""


class _AgentDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    # 会话绑定列 agent_session.agent_id 只有 64 个字符。
    slug: str = Field(pattern=r"^[a-z][a-z0-9_-]*$", min_length=1, max_length=64)
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128, pattern=r"^[^\p{Cc}]+$")]
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000, pattern=r"^[^\x00]*$")] = ""
    enabled: bool = False


class AgentCreate(_AgentDraft):
    backend_id: Literal["LeaderAgent", "SubAgentGraph"]
    internal_only: bool


class AgentCopy(_AgentDraft):
    source_id: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$", min_length=1, max_length=128)


class _SharedConfig(TypedDict, total=False):
    """从持久配置投影，排除用户技能、模型绑定、文件路径及运行身份。"""

    system_prompt: str
    summary_prompt: str
    summary_threshold: PositiveInt
    summary_keep_messages: PositiveInt
    summary_tool_result_token_limit: PositiveInt
    require_mcp_tools: bool
    mcps: list[str]


_shared_config = TypeAdapter(_SharedConfig)


async def create_agent(db: AsyncSession, draft: AgentCreate | AgentCopy) -> AgentResponse:
    """仅插入新记录，复制时与源角色配置更新串行化。"""
    if draft.slug == "settings" or draft.slug in {slug.lower() for slug in discover_agents()}:
        raise AgentSlugConflict

    repository = AgentRepository(db)
    if isinstance(draft, AgentCopy):
        source = await repository.get_by_slug(draft.source_id, for_update=True)
        if source is None:
            raise LookupError("来源智能体不存在")
        backend_id, internal_only = source.backend_id, source.internal_only
        config = _shared_config.validate_python(source.agent_config, strict=True)
        # 空列表表示全部服务，绝不能通过过滤无效项把受限列表变成空列表。
        servers = config.get("mcps", [])
        available = set(list_mcp_servers())
        if len(set(servers)) != len(servers) or any(not s or s.strip() != s or s not in available for s in servers):
            raise ValueError("来源智能体的 MCP 服务选择无效")
    else:
        backend_id, internal_only = draft.backend_id, draft.internal_only
        config = {}

    definition = AgentLibrary(
        slug=draft.slug, name=draft.name, description=draft.description,
        backend_id=backend_id, internal_only=internal_only, context=dict(config),
    )
    definition.validate_context(get_agent_class(backend_id).agent_context)
    if not await repository.insert_agent(definition=definition, enabled=draft.enabled):
        raise AgentSlugConflict
    await db.commit()
    return AgentResponse(
        id=draft.slug, name=draft.name, description=draft.description,
        internal_only=internal_only, enabled=draft.enabled,
    )
