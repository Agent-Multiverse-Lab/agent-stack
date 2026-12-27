from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import AuthenticatedUser
from backend.infrastructure.database import get_db
from backend.services.workspace_service.mentions import search_files

from .schemas import MentionFile

router = APIRouter(prefix="/mention", tags=["mention"])


@router.get("/search")
async def search_mention_files(
    current_user: AuthenticatedUser,
    response: Response,
    query: str = Query(default="", max_length=256),
    thread_id: str | None = Query(default=None, min_length=1, max_length=128),
    project_id: str | None = Query(default=None, min_length=1, max_length=64),
    db: AsyncSession = Depends(get_db),
) -> list[MentionFile]:
    """按名称和路径搜索工作区文件和目录。空关键字只列顶层候选。"""
    response.headers["Cache-Control"] = "no-store"
    try:
        return await search_files(db, uid=current_user.uid, thread_id=thread_id, query=query, project_id=project_id)
    except LookupError as exc:
        raise HTTPException(404, detail="Project not found" if project_id and not thread_id else "Agent session not found") from exc
    except ValueError as exc:
        raise HTTPException(422, detail="Invalid workspace") from exc
    except (OSError, RuntimeError) as exc:
        raise HTTPException(502, detail="Workspace search unavailable") from exc
