"""仅列出当前用户能直接启动的角色。"""

from fastapi import APIRouter

from backend.agents.repositories import AgentRepository
from backend.api.entities.agent import AgentResponse

from .controllers import Context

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
