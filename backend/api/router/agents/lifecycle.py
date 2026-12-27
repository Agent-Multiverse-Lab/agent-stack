"""全局智能体的创建入口。"""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import AdminUser
from backend.infrastructure.database import get_db
from backend.services.agent_service.lifecycle import AgentSlugConflict, create_agent

from .schemas import AgentCopy, AgentCreate, AgentResponse

router = APIRouter(prefix="/agent", tags=["agent"])


@router.post("", status_code=status.HTTP_201_CREATED, response_model_exclude_none=True)
async def create_shared_agent(
    payload: AgentCreate | AgentCopy, current_user: AdminUser, db: AsyncSession = Depends(get_db),
) -> AgentResponse:
    """新建或复制全局共享智能体，副本沿用来源的执行图与可见性。"""
    try:
        return await create_agent(db, payload)
    except AgentSlugConflict as exc:
        raise HTTPException(status_code=409, detail="智能体 ID 已占用或预留") from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="来源智能体不存在") from exc
    except ValueError as exc:
        # 校验错误可能包含源记录的配置值。
        raise HTTPException(status_code=422, detail="执行图或来源智能体配置无效") from exc
