from fastapi import APIRouter

from .agent_router import agent_router
from .auth_router import router as auth_router
from .knowledge_router import router as knowledge_router
from .knowledge_workspace_router import router as knowledge_workspace_router
from .library_router import router as library_router
from .model_provider_router import router as model_provider_router
from .project_router import router as project_router
from .skill_router import router as skill_router
from .task_router import router as task_router
from .thread_router import creation_router
from .thread_router import router as thread_router
from .tool_router import router as tool_router
from .workspace_router import router as workspace_router

api_router = APIRouter()
api_router.include_router(task_router)
api_router.include_router(agent_router)
api_router.include_router(auth_router)
api_router.include_router(knowledge_router)
api_router.include_router(knowledge_workspace_router)
api_router.include_router(library_router)
api_router.include_router(model_provider_router)
api_router.include_router(project_router)
api_router.include_router(workspace_router)
api_router.include_router(skill_router)
api_router.include_router(creation_router)
api_router.include_router(thread_router)
api_router.include_router(tool_router)

__all__ = ["api_router"]
