"""用户自行安排的 Agent 定时任务。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import AuthenticatedUser
from backend.api.errors import agent_response as respond
from backend.configs import config
from backend.infrastructure.database import get_db
from backend.services.agent_service import schedules

from .schemas import ScheduleCreate, ScheduleOccurrenceView, ScheduleUpdate, ScheduleView

router = APIRouter(prefix="/scheduled-tasks", tags=["scheduled-tasks"])
Database = Annotated[AsyncSession, Depends(get_db)]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0)]


@router.post("", status_code=201, response_model=ScheduleView)
async def create_schedule(
    payload: ScheduleCreate, user: AuthenticatedUser, db: Database, idempotency_key: Annotated[UUID | None, Header()] = None,
):
    """向已有会话定时发送消息。start_at 必须带时区。"""
    if not config.enable_run_queue:
        raise HTTPException(503, "请开启队列模式")
    row = await respond(schedules.create_schedule(db, str(user.uid), payload, idempotency_key))
    return await respond(schedules.schedule_detail(db, user.uid, row.schedule_id))


@router.get("", response_model=list[ScheduleView])
async def list_schedules(user: AuthenticatedUser, db: Database, limit: Limit = 50, offset: Offset = 0):
    return await schedules.list_schedules(db, user.uid, limit, offset)


@router.get("/{schedule_id}", response_model=ScheduleView)
async def get_schedule(schedule_id: str, user: AuthenticatedUser, db: Database):
    return await respond(schedules.schedule_detail(db, user.uid, schedule_id))


@router.get("/{schedule_id}/occurrences", response_model=list[ScheduleOccurrenceView])
async def list_occurrences(schedule_id: str, user: AuthenticatedUser, db: Database, limit: Limit = 50, offset: Offset = 0):
    """倒序查询本人计划的每次触发及对应输入、轮次。"""
    return await respond(schedules.list_occurrences(db, str(user.uid), schedule_id, limit, offset))


@router.post("/{schedule_id}/run-now", response_model=ScheduleOccurrenceView)
async def run_now(schedule_id: str, user: AuthenticatedUser, db: Database, idempotency_key: Annotated[UUID, Header()]):
    """手动运行一次。重试同一操作时复用 Idempotency-Key。"""
    if not config.enable_run_queue:
        raise HTTPException(503, "请开启队列模式")
    return await respond(schedules.run_now(db, str(user.uid), schedule_id, idempotency_key))


@router.patch("/{schedule_id}", response_model=ScheduleView)
async def update_schedule(schedule_id: str, payload: ScheduleUpdate, user: AuthenticatedUser, db: Database):
    """只更新传入字段。显式传 null 可移除名称、模型覆盖或重复间隔。"""
    if payload.enabled and not config.enable_run_queue:
        raise HTTPException(503, "请开启队列模式")
    await respond(schedules.update_schedule(db, user.uid, schedule_id, payload))
    return await respond(schedules.schedule_detail(db, user.uid, schedule_id))


@router.delete("/{schedule_id}", status_code=204)
async def delete_schedule(schedule_id: str, user: AuthenticatedUser, db: Database):
    await respond(schedules.delete_schedule(db, user.uid, schedule_id))
