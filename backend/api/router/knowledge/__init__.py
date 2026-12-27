"""集中注册知识库、图谱、统计、评估与工作区接口。"""

from fastapi import APIRouter

from .bases import router as bases_router
from .dashboard import router as dashboard_router
from .evaluation import router as evaluation_router
from .graph import graph as graph_router
from .mcp import router as mcp_router
from .workspace import router as workspace_router

knowledge_router = APIRouter()
knowledge_router.include_router(bases_router)
knowledge_router.include_router(graph_router)
knowledge_router.include_router(dashboard_router)
knowledge_router.include_router(evaluation_router)
knowledge_router.include_router(mcp_router)
knowledge_router.include_router(workspace_router)
