"""知识库工作区 HTTP 接口。"""

from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.entities.knowledge_workspace import (
    KnowledgeBaseUpdate,
    KnowledgeEvaluationCreate,
    KnowledgeFileUpdate,
    KnowledgeFolderCreate,
    KnowledgeTaskCreate,
)
from backend.api.entities.tasks import TaskDetail
from backend.api.router.knowledge_access import check_personal_route
from backend.api.router.knowledge_response import respond
from backend.database import get_db
from backend.service import knowledge_service, task_service
from backend.service import knowledge_workspace_service as workspace
from backend.utils.auth import AuthenticatedUser

router = APIRouter(dependencies=[Depends(check_personal_route)], prefix="/knowledge/bases/{kb_id}", tags=["knowledge"])


@router.get("/settings")
async def settings(kb_id: str, current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db)):
    return await respond(workspace.get_settings(db, current_user.uid, kb_id))


@router.post("/settings")
async def save_settings(
    kb_id: str, payload: KnowledgeBaseUpdate, current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db)
):
    return await respond(workspace.update_settings(db, current_user.uid, kb_id, payload))


@router.get("/folders")
async def folders(kb_id: str, current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db)):
    return await respond(workspace.list_folders(db, current_user.uid, kb_id))


@router.post("/folders")
async def create_folder(
    kb_id: str,
    payload: KnowledgeFolderCreate,
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
):
    return await respond(workspace.save_folder(db, current_user.uid, kb_id, payload))


@router.post("/folders/{folder_id}")
async def update_folder(
    kb_id: str,
    folder_id: str,
    payload: KnowledgeFolderCreate,
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
):
    return await respond(workspace.save_folder(db, current_user.uid, kb_id, payload, folder_id))


@router.delete("/folders/{folder_id}")
async def delete_folder(
    kb_id: str, folder_id: str, current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db)
):
    return await respond(workspace.delete_folder(db, current_user.uid, kb_id, folder_id))


@router.post("/files/{file_id}/metadata")
async def update_file(
    kb_id: str,
    file_id: str,
    payload: KnowledgeFileUpdate,
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
):
    return await respond(workspace.update_file(db, current_user.uid, kb_id, file_id, payload))


@router.get("/files/{file_id}/download")
async def download_file(
    kb_id: str, file_id: str, current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db)
):
    name, content_type, content = await respond(
        knowledge_service.download_file(db, uid=current_user.uid, kb_id=kb_id, file_id=file_id)
    )
    return Response(
        content,
        media_type=content_type,
        headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(name, safe="")},
    )


@router.get("/tasks")
async def tasks(kb_id: str, current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db)):
    return await respond(task_service.list_tasks(db, current_user.uid, kb_id))


@router.post("/tasks", status_code=202, response_model=TaskDetail)
async def create_task(kb_id: str, payload: KnowledgeTaskCreate, current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db)):
    return await respond(task_service.create_task(db, current_user.uid, kb_id, payload.operation, payload.model_dump(exclude_unset=True)))


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(
    kb_id: str, task_id: str, current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db)
):
    return await respond(task_service.cancel_task(db, current_user.uid, task_id, kb_id=kb_id))


@router.post("/evaluations", status_code=202, response_model=TaskDetail)
async def evaluate(
    kb_id: str,
    payload: KnowledgeEvaluationCreate,
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
):
    return await respond(task_service.create_task(db, current_user.uid, kb_id, "evaluate", payload.model_dump()))


@router.post("/tasks/pending/{operation}", status_code=202, response_model=TaskDetail)
async def process_pending(
    kb_id: str,
    operation: Literal["parse", "index"],
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
):
    """按登记时的状态选取未被占用的文件，重复提交返回同一活动批次。"""
    return await respond(task_service.create_task(db, current_user.uid, kb_id, operation, {}, all_pending=True))
