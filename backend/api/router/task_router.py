"""用户级任务中心与 Agent 定时计划。"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.entities.tasks import (
    ScheduleCreate,
    ScheduleUpdate,
    ScheduleView,
    TaskDetail,
    TaskStatus,
    TaskView,
)
from backend.configs import config
from backend.database import get_db
from backend.service import agent_schedule_service as schedules
from backend.service import task_service as tasks
from backend.utils.auth import AuthenticatedUser

router = APIRouter(tags=["任务中心"])
Database = Annotated[AsyncSession, Depends(get_db)]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0)]


async def _respond(operation):
    try:
        return await operation
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/tasks", response_model=list[TaskView])
async def list_tasks(
    user: AuthenticatedUser,
    db: Database,
    kb_id: str | None = None,
    status: TaskStatus | None = None,
    operation: Literal["parse", "index", "extract", "delete", "evaluate"] | None = None,
    limit: Limit = 50,
    offset: Offset = 0,
):
    """跨知识库查询当前用户的任务，completed 包含已处理的失败项。"""
    return await _respond(
        tasks.list_tasks(db, user.uid, kb_id, status=status, operation=operation, limit=limit, offset=offset)
    )


@router.get("/tasks/{task_id}", response_model=TaskDetail)
async def get_task(task_id: str, user: AuthenticatedUser, db: Database):
    return await _respond(tasks.get_task(db, user.uid, task_id))


@router.post("/tasks/{task_id}/cancel", response_model=TaskDetail)
async def cancel_task(task_id: str, user: AuthenticatedUser, db: Database):
    """等待中的任务立即取消，执行中的任务在当前文件或样本完成后停止。"""
    return await _respond(tasks.cancel_task(db, user.uid, task_id))


@router.post("/tasks/{task_id}/retry", status_code=202, response_model=TaskDetail)
async def retry_parse(task_id: str, user: AuthenticatedUser, db: Database):
    """为原解析任务中未成功的文件创建新任务。"""
    return await _respond(tasks.retry_parse(db, user.uid, task_id))


@router.post("/agent/schedules", status_code=201, response_model=ScheduleView)
async def create_schedule(payload: ScheduleCreate, user: AuthenticatedUser, db: Database):
    """向已有会话定时发送消息。start_at 必须带时区。"""
    if not config.enable_run_queue:
        raise HTTPException(503, "请开启队列模式")
    return await _respond(schedules.create_schedule(db, user.uid, payload))


@router.get("/agent/schedules", response_model=list[ScheduleView])
async def list_schedules(user: AuthenticatedUser, db: Database, limit: Limit = 50, offset: Offset = 0):
    return await schedules.list_schedules(db, user.uid, limit, offset)


@router.get("/agent/schedules/{schedule_id}", response_model=ScheduleView)
async def get_schedule(schedule_id: str, user: AuthenticatedUser, db: Database):
    return await _respond(schedules.get_schedule(db, user.uid, schedule_id))


@router.patch("/agent/schedules/{schedule_id}", response_model=ScheduleView)
async def update_schedule(schedule_id: str, payload: ScheduleUpdate, user: AuthenticatedUser, db: Database):
    return await _respond(schedules.set_enabled(db, user.uid, schedule_id, payload.enabled))


@router.delete("/agent/schedules/{schedule_id}", status_code=204)
async def delete_schedule(schedule_id: str, user: AuthenticatedUser, db: Database):
    await _respond(schedules.delete_schedule(db, user.uid, schedule_id))
