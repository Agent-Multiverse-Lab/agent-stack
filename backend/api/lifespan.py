from contextlib import asynccontextmanager

from fastapi import FastAPI

from backend.api.knowledge_mcp import KnowledgeMcp
from backend.infrastructure.database import postgres_manager
from backend.infrastructure.observability import logger
from backend.infrastructure.storage import close_async_redis_client
from backend.services.identity_service import verify_required_auth_settings
from backend.services.model_service.service import refresh_model_list_cache


@asynccontextmanager
async def lifespan(app: FastAPI):
    verify_required_auth_settings()

    await postgres_manager.initialize()
    try:
        async with postgres_manager.get_async_session_context() as db:
            if not await refresh_model_list_cache(
                db,
                raise_on_database_error=True,
            ):
                logger.warning("启动时模型列表缓存预热失败。")
        app.state.knowledge_mcp = KnowledgeMcp()
        async with app.state.knowledge_mcp.manager.run():
            logger.info("FastAPI 服务已启动。")
            yield
    finally:
        await close_async_redis_client()
        await postgres_manager.dispose()
        logger.info("FastAPI 服务已关闭。")
