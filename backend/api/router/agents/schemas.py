"""Agent 管理和会话提及接口的请求与响应模型。"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints

from backend.agents.schemas import AgentContext as AgentContext
from backend.agents.schemas import AgentResponse as AgentResponse
from backend.service.mention_file_service import MentionFile as MentionFile


class CooperationSettingsUpdate(BaseModel):
    """整组替换部署范围的协作限制。"""

    model_config = ConfigDict(extra="forbid")

    max_cooperation_depth: int = Field(strict=True, ge=0, le=2_147_483_647)
    max_cooperation_concurrency: int = Field(strict=True, ge=1, le=2_147_483_647)


class CooperationSettingsResponse(BaseModel):
    max_cooperation_depth: int
    max_cooperation_concurrency: int
    overridden: bool


class AgentMcpBinding(BaseModel):
    id: str
    name: str
    mcps: list[str]


class AgentMcpSettings(BaseModel):
    servers: list[str]
    agents: list[AgentMcpBinding]


class McpAssignedAgent(BaseModel):
    id: str
    name: str
    enabled: bool
    all_servers: bool


class McpCatalogServer(BaseModel):
    name: str
    transport: Literal["streamable_http", "sse", "websocket"] | None
    agents: list[McpAssignedAgent]
    tools: list[str]
    discovery_failed: bool


class McpCatalog(BaseModel):
    discovered_at: datetime | None
    servers: list[McpCatalogServer]


class AgentMcpUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # 必填。null 明确表示全部服务，拒绝将空选择隐式扩大为全部。
    servers: list[str] | None


class AgentUpdateRequest(BaseModel):
    """只更新数据库 Agent 的基础展示字段和启用状态。"""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)] | None = None
    description: str | None = None
    enabled: StrictBool | None = None


class MentionSessionItem(BaseModel):
    thread_id: str
    title: str | None
    updated_at: datetime | None
