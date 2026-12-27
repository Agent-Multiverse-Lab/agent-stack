from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import AuthenticatedUser
from backend.infrastructure.database import get_db
from backend.services.agent_service import projects as project_service

from .schemas import HistoryCandidates, ProjectRequest, ProjectResponse, ProjectUpdateRequest

router = APIRouter(prefix="/projects", tags=["会话项目"])


@router.post("", response_model=ProjectResponse)
async def create_project(
    payload: ProjectRequest, current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db),
    key: str | None = Header(None, alias="Idempotency-Key", min_length=1, max_length=128),
):
    try:
        return await project_service.create_project(
            db, uid=current_user.uid, name=payload.name, workdir_path=payload.workdir_path, key=key,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("", response_model=list[ProjectResponse])
async def list_projects(current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db)):
    return await project_service.list_projects(db, uid=current_user.uid)


@router.get("/history-candidates", response_model=HistoryCandidates)
async def history_candidates(
    current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db), query: str = Query("", max_length=255),
    offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100),
):
    return await project_service.list_history_candidates(db, uid=current_user.uid, query=query, offset=offset, limit=limit)


@router.put("/{project_id}", response_model=ProjectResponse)
async def update_project(
    project_id: str, payload: ProjectUpdateRequest,
    current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db),
):
    try:
        return await project_service.update_project(
            db, uid=current_user.uid, project_id=project_id, fields=payload.model_dump(exclude_unset=True),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("/{project_id}", status_code=204)
async def delete_project(project_id: str, current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db)):
    try:
        await project_service.delete_project(db, uid=current_user.uid, project_id=project_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return Response(status_code=204)
