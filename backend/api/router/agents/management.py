"""管理入口，公开会话使用单独的 Agent 目录。"""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.agents.repositories import AgentRepository
from backend.agents.repositories.cooperation_settings import (
    CooperationLimits,
    get_cooperation_limits,
    reset_cooperation_limits,
    save_cooperation_limits,
)
from backend.agents.services import agent_service
from backend.api.dependencies.auth import AdminUser, AuthenticatedUser
from backend.database import get_db

from .schemas import (
    AgentContext,
    AgentResponse,
    AgentUpdateRequest,
    CooperationSettingsResponse,
    CooperationSettingsUpdate,
)

agent_router = APIRouter(prefix="/agent", tags=["agent"])


@agent_router.get("", response_model=list[AgentResponse], response_model_exclude_none=True)
async def list_agents(
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
) -> list[AgentResponse]:
    """读取已认证用户可查看的数据库 Agent 列表。"""
    repository = AgentRepository(db)
    agents = await repository.list_agents(include_disabled=True)
    return [
        AgentResponse(
            id=agent.slug,
            name=agent.name,
            description=agent.description,
            internal_only=agent.internal_only,
            enabled=agent.enabled,
        )
        for agent in agents
    ]


@agent_router.get("/settings/cooperation", response_model=CooperationSettingsResponse)
async def read_cooperation_settings(
    current_user: AdminUser, db: AsyncSession = Depends(get_db),
) -> CooperationLimits:
    """读取当前部署的有效协作限制和配置来源。"""
    return await get_cooperation_limits(db)


@agent_router.put("/settings/cooperation", response_model=CooperationSettingsResponse)
async def update_cooperation_settings(
    payload: CooperationSettingsUpdate, current_user: AdminUser, db: AsyncSession = Depends(get_db),
) -> CooperationLimits:
    """保存整组限制，已经持有执行名额的任务继续运行。"""
    await save_cooperation_limits(db, **payload.model_dump())
    return await get_cooperation_limits(db)


@agent_router.delete("/settings/cooperation", response_model=CooperationSettingsResponse)
async def clear_cooperation_settings(
    current_user: AdminUser, db: AsyncSession = Depends(get_db),
) -> CooperationLimits:
    """删除管理员覆盖值，恢复部署默认值。"""
    await reset_cooperation_limits(db)
    return await get_cooperation_limits(db)


@agent_router.get("/{agent_id}", response_model=AgentContext)
async def read_agent_context(
    agent_id: str,
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
) -> AgentContext:
    """读取已认证用户查看的 Agent 基础配置。"""
    context = await agent_service.get_agent_context(db, agent_id, current_user)
    if context is None:
        raise HTTPException(status_code=404, detail="Agent 不存在")
    return context


@agent_router.put("/{agent_id}", response_model=AgentResponse, response_model_exclude_none=True)
async def update_agent(
    agent_id: str,
    payload: AgentUpdateRequest,
    current_user: AuthenticatedUser,
    db: AsyncSession = Depends(get_db),
) -> AgentResponse:
    """保存已认证用户对 Agent 基础字段的修改。"""
    try:
        agent = await agent_service.update_agent(
            db,
            agent_id,
            payload.model_dump(exclude_unset=True),
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    return AgentResponse(
        id=agent.slug,
        name=agent.name,
        description=agent.description,
        internal_only=agent.internal_only,
        enabled=agent.enabled,
    )
