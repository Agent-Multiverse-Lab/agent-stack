"""仅列出当前用户能直接启动的角色。"""

from fastapi import APIRouter

from backend.services.agent_service.repositories import AgentRepository

from .controllers import Context
from .schemas import AgentResponse

router = APIRouter()


@router.get("/", response_model=list[AgentResponse], response_model_exclude_none=True)
async def list_public_agents(context: Context) -> list[AgentResponse]:
    agents = await AgentRepository(context.db).list_agents(public_only=True)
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
