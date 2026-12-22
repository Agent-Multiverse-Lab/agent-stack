from fastapi import APIRouter

from .agents.management import agent_router
from .auth_router import router as auth_router
from .extensions.skills import router as skill_router
from .extensions.tools import router as tool_router
from .knowledge_dashboard import router as knowledge_dashboard_router
from .knowledge_evaluation import router as evaluation_router
from .knowledge_graph import graph as knowledge_graph_router
from .knowledge_router import router as knowledge_router
from .knowledge_workspace_router import router as knowledge_workspace_router
from .model_provider_router import router as model_provider_router
from .public_v1.agents import public_agents_router
from .sandbox_router import router as sandbox_router
from .schedules import router as schedule_router
from .task_router import router as task_router
from .workspace.projects import router as project_router

api_router = APIRouter()
api_router.include_router(task_router)
api_router.include_router(public_agents_router)
api_router.include_router(agent_router)
api_router.include_router(schedule_router)
api_router.include_router(auth_router)
api_router.include_router(knowledge_router)
api_router.include_router(knowledge_graph_router)
api_router.include_router(knowledge_dashboard_router)
api_router.include_router(evaluation_router)
api_router.include_router(knowledge_workspace_router)
api_router.include_router(model_provider_router)
api_router.include_router(project_router)
api_router.include_router(sandbox_router)
api_router.include_router(skill_router)
api_router.include_router(tool_router)

__all__ = ["api_router"]
