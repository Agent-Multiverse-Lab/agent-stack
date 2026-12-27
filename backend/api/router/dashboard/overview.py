"""全站用量，只向部署管理员开放聚合数据。"""

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import AdminUser
from backend.infrastructure.database import get_db
from backend.services.agent_service.dashboard_usage import agent_sessions, usage_stats
from backend.services.knowledge_service.dashboard import knowledge_stats

from .schemas import DashboardStats

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


@router.get("/stats", response_model=DashboardStats)
async def dashboard_stats(
    current_user: AdminUser,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db)],
    days: Annotated[int, Query(ge=1, le=90)] = 14,
) -> DashboardStats:
    """按 UTC 自然日聚合，起止日期均包含在内。知识库存量不随范围变化。"""
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    end = today + timedelta(days=1)
    start = end - timedelta(days=days)
    response.headers["Cache-Control"] = "private, no-store"
    return DashboardStats(
        start_date=start.date(),
        end_date=today.date(),
        usage=await usage_stats(db, start, end),
        agents=await agent_sessions(db, start, end),
        knowledge=await knowledge_stats(db, start, end),
    )
