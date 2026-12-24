"""用户自行安排的 Agent 定时任务。"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from backend.agents.services import schedule_service as schedules
from backend.api.dependencies.auth import AuthenticatedUser
from backend.api.errors import agent_response as respond
from backend.configs import config
from backend.database import get_db

from .schemas import ScheduleCreate, ScheduleOccurrenceView, ScheduleUpdate, ScheduleView

router = APIRouter(prefix="/scheduled-tasks", tags=["scheduled-tasks"])
Database = Annotated[AsyncSession, Depends(get_db)]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0)]


@router.post("", status_code=201, response_model=ScheduleView)
async def create_schedule(payload: ScheduleCreate, user: AuthenticatedUser, db: Database):
    """向已有会话定时发送消息。start_at 必须带时区。"""
    if not config.enable_run_queue:
        raise HTTPException(503, "请开启队列模式")
    return await respond(schedules.create_schedule(db, str(user.uid), payload))


@router.get("", response_model=list[ScheduleView])
async def list_schedules(user: AuthenticatedUser, db: Database, limit: Limit = 50, offset: Offset = 0):
    return await schedules.list_schedules(db, user.uid, limit, offset)


@router.get("/{schedule_id}", response_model=ScheduleView)
async def get_schedule(schedule_id: str, user: AuthenticatedUser, db: Database):
    return await respond(schedules.get_schedule(db, user.uid, schedule_id))


@router.get("/{schedule_id}/occurrences", response_model=list[ScheduleOccurrenceView])
async def list_occurrences(schedule_id: str, user: AuthenticatedUser, db: Database, limit: Limit = 50, offset: Offset = 0):
    """倒序查询本人计划的每次触发及对应输入、轮次。"""
    return await respond(schedules.list_occurrences(db, str(user.uid), schedule_id, limit, offset))


@router.patch("/{schedule_id}", response_model=ScheduleView)
async def update_schedule(schedule_id: str, payload: ScheduleUpdate, user: AuthenticatedUser, db: Database):
    return await respond(schedules.set_enabled(db, user.uid, schedule_id, payload.enabled))


@router.delete("/{schedule_id}", status_code=204)
async def delete_schedule(schedule_id: str, user: AuthenticatedUser, db: Database):
    await respond(schedules.delete_schedule(db, user.uid, schedule_id))
