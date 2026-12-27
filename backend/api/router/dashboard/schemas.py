"""管理员数据总览的只读契约。"""

from datetime import date

from pydantic import BaseModel

from backend.service.dashboard_knowledge import KnowledgeStats
from backend.service.dashboard_usage import AgentSessions, UsageStats


class DashboardStats(BaseModel):
    start_date: date
    end_date: date
    usage: UsageStats
    agents: list[AgentSessions]
    knowledge: KnowledgeStats
