"""Agent 管理和会话提及接口的请求与响应模型。"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints

from backend.services.agent_service.lifecycle import AgentCopy as AgentCopy
from backend.services.agent_service.lifecycle import AgentCreate as AgentCreate
from backend.services.agent_service.schemas import AgentContext as AgentContext
from backend.services.agent_service.schemas import AgentResponse as AgentResponse
from backend.services.agent_service.schemas import AnswerFeedbackValue
from backend.services.agent_service.schemas import FeedbackRating as FeedbackRating
from backend.services.workspace_service.mentions import MentionFile as MentionFile


class AnswerFeedbackPage(BaseModel):
    items: list[AnswerFeedbackValue]
    next_before: int | None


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


class AgentModelUpdate(BaseModel):
    """两个字段都必须明确提交。新值为 null 时清除协作模型绑定。"""

    model_config = ConfigDict(extra="forbid")

    expected_model_spec: str | None = Field(min_length=1)
    model_spec: str | None = Field(pattern=r"^[^:\s\x00]+:[^\x00]+$")


class AgentSummarySnapshot(BaseModel):
    """允许对比旧配置，包括尚未使用标准占位符的历史模板。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    summary_threshold: int
    summary_keep_messages: int
    summary_tool_result_token_limit: int
    summary_prompt: str


class AgentSummarySettings(AgentSummarySnapshot):
    summary_threshold: int = Field(ge=1, le=2_147_483_647)
    summary_keep_messages: int = Field(ge=1, le=2_147_483_647)
    summary_tool_result_token_limit: int = Field(ge=0, le=2_147_483_647)
    # 运行时使用 str.format。只允许一个 {messages}，字面花括号必须成对转义。
    summary_prompt: str = Field(
        max_length=65536,
        pattern=r"^(?:(?:[^{}\x00]|\{\{|\}\})*\{messages\}(?:[^{}\x00]|\{\{|\}\})*)?$",
    )


class AgentSummaryUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected: AgentSummarySnapshot
    summary: AgentSummarySettings


class AgentPromptUpdate(BaseModel):
    """只接受编辑前后的提示词正文，保留空格和换行。"""

    model_config = ConfigDict(extra="forbid")

    expected_system_prompt: str
    system_prompt: str = Field(max_length=65536, pattern=r"^[^\x00]*$")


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
