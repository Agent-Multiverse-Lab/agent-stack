"""管理员数据总览的只读契约。"""

from datetime import date, datetime

from pydantic import BaseModel

from backend.api.middleware.diagnostics import RequestEvent
from backend.services.agent_service.dashboard_usage import AgentSessions, UsageStats
from backend.services.knowledge_service.dashboard import KnowledgeStats


class DashboardStats(BaseModel):
    start_date: date
    end_date: date
    usage: UsageStats
    agents: list[AgentSessions]
    knowledge: KnowledgeStats


class Diagnostics(BaseModel):
    sampled_at: datetime
    settings: dict[str, bool | int | str]
    events: list[RequestEvent]
