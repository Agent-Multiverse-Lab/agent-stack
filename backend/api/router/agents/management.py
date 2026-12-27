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
from backend.extensions.mcp.service import list_mcp_servers

from .schemas import (
    AgentContext,
    AgentMcpBinding,
    AgentMcpSettings,
    AgentMcpUpdate,
    AgentModelUpdate,
    AgentPromptUpdate,
    AgentResponse,
    AgentSummaryUpdate,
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


@agent_router.get("/settings/mcp", response_model=AgentMcpSettings)
async def read_mcp_settings(
    current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db),
) -> AgentMcpSettings:
    """只读服务名称和各角色的选择，不连接服务或返回连接参数。"""
    agents = await AgentRepository(db).list_agents(include_disabled=True)
    return AgentMcpSettings(
        servers=list(list_mcp_servers()),
        agents=[
            AgentMcpBinding(id=a.slug, name=a.name, mcps=(a.agent_config or {}).get("mcps") or [])
            for a in agents
        ],
    )


@agent_router.put("/{agent_id}/model", status_code=status.HTTP_204_NO_CONTENT)
async def update_agent_model(
    agent_id: str, payload: AgentModelUpdate, current_user: AdminUser, db: AsyncSession = Depends(get_db),
) -> None:
    """管理员选择或清除角色的协作模型，不改写已有会话或请求。"""
    try:
        await agent_service.set_agent_model(
            db, agent_id, expected=payload.expected_model_spec, model_spec=payload.model_spec,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except agent_service.AgentConfigConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@agent_router.put("/{agent_id}/summary", status_code=status.HTTP_204_NO_CONTENT)
async def update_agent_summary(
    agent_id: str, payload: AgentSummaryUpdate, current_user: AdminUser, db: AsyncSession = Depends(get_db),
) -> None:
    """管理员修改新会话的摘要参数与模板。"""
    try:
        await agent_service.set_agent_summary(
            db, agent_id, expected=payload.expected.model_dump(), summary=payload.summary.model_dump(),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except agent_service.AgentConfigConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@agent_router.put("/{agent_id}/prompt", status_code=status.HTTP_204_NO_CONTENT)
async def update_agent_prompt(
    agent_id: str, payload: AgentPromptUpdate, current_user: AdminUser, db: AsyncSession = Depends(get_db),
) -> None:
    """管理员修改新会话使用的系统提示词，遇到并发编辑时要求重新读取。"""
    try:
        await agent_service.set_agent_prompt(
            db, agent_id, expected=payload.expected_system_prompt, prompt=payload.system_prompt,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except agent_service.AgentConfigConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@agent_router.put("/{agent_id}/mcp", response_model=list[str])
async def update_mcp_binding(
    agent_id: str, payload: AgentMcpUpdate, current_user: AdminUser, db: AsyncSession = Depends(get_db),
) -> list[str]:
    """管理员为智能体选择服务，已有会话的快照不变。"""
    try:
        return await agent_service.set_agent_mcps(db, agent_id, payload.servers)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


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
