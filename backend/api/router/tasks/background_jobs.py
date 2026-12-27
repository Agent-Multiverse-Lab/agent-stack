"""用户级任务中心。"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import AuthenticatedUser
from backend.api.errors import knowledge_response as respond
from backend.infrastructure.database import get_db
from backend.services.knowledge_service import tasks

from .schemas import TaskDetail, TaskListItem, TaskStatus, TaskSummary

router = APIRouter(tags=["任务中心"])
Database = Annotated[AsyncSession, Depends(get_db)]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0)]
Search = Annotated[str | None, Query(max_length=128)]
Operation = Literal["parse", "index", "extract", "delete", "evaluate", "benchmark", "evaluation_run"]


@router.get("/tasks", response_model=list[TaskListItem])
async def list_tasks(
    user: AuthenticatedUser,
    db: Database,
    kb_id: str | None = None,
    status: TaskStatus | None = None,
    operation: Operation | None = None,
    q: Search = None,
    limit: Limit = 50,
    offset: Offset = 0,
):
    """跨知识库查询当前用户的任务，completed 包含已处理的失败项。"""
    return await respond(tasks.list_tasks(
        db, user.uid, kb_id, status=status, operation=operation, limit=limit, offset=offset, q=q, include_kb_name=True
    ))


@router.get("/tasks/summary", response_model=TaskSummary)
async def task_summary(
    user: AuthenticatedUser,
    db: Database,
    kb_id: str | None = None,
    operation: Operation | None = None,
    q: Search = None,
):
    """统计同一检索范围内各状态的任务总数，不受分页影响。"""
    return await respond(tasks.task_summary(db, user.uid, kb_id, operation=operation, q=q))


@router.get("/tasks/{task_id}", response_model=TaskDetail)
async def get_task(task_id: str, user: AuthenticatedUser, db: Database):
    return await respond(tasks.get_task(db, user.uid, task_id))


@router.post("/tasks/{task_id}/cancel", response_model=TaskDetail)
async def cancel_task(task_id: str, user: AuthenticatedUser, db: Database):
    """等待中的任务立即取消，执行中的任务在当前文件或样本完成后停止。"""
    return await respond(tasks.cancel_task(db, user.uid, task_id))


@router.post("/tasks/{task_id}/retry", status_code=202, response_model=TaskDetail)
async def retry_parse(task_id: str, user: AuthenticatedUser, db: Database):
    """为原解析任务中未成功的文件创建新任务。"""
    return await respond(tasks.retry_parse(db, user.uid, task_id))
