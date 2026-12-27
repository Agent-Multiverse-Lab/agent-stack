from fastapi import APIRouter

from .agents.lifecycle import router as agent_lifecycle_router
from .agents.management import agent_router
from .agents.mention_files import router as mention_files_router
from .agents.mention_sessions import router as mention_resources_router
from .dashboard.overview import router as dashboard_router
from .extensions.skills import router as skill_router
from .extensions.tools import router as tool_router
from .identity.auth import router as auth_router
from .identity.personal_keys import router as personal_keys_router
from .identity.user_admin import router as user_admin_router
from .knowledge import knowledge_router
from .models.providers import router as model_provider_router
from .public_v1 import public_agents_router
from .public_v1.personal_knowledge import router as personal_knowledge_router
from .tasks.background_jobs import router as task_router
from .tasks.schedules import router as schedule_router
from .workspace.projects import router as project_router
from .workspace.sandbox import router as sandbox_router

api_router = APIRouter()
api_router.include_router(task_router)
api_router.include_router(public_agents_router)
api_router.include_router(personal_knowledge_router)
api_router.include_router(agent_router)
api_router.include_router(agent_lifecycle_router)
api_router.include_router(mention_files_router)
api_router.include_router(mention_resources_router)
api_router.include_router(schedule_router)
api_router.include_router(auth_router)
api_router.include_router(personal_keys_router)
api_router.include_router(dashboard_router)
api_router.include_router(user_admin_router)
api_router.include_router(knowledge_router)
api_router.include_router(model_provider_router)
api_router.include_router(project_router)
api_router.include_router(sandbox_router)
api_router.include_router(skill_router)
api_router.include_router(tool_router)

__all__ = ["api_router"]
