"""Agent 管理和会话提及接口的请求与响应模型。"""

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, StrictBool, StringConstraints

from backend.agents.schemas import AgentContext as AgentContext
from backend.agents.schemas import AgentResponse as AgentResponse
from backend.service.mention_file_service import MentionFile as MentionFile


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
