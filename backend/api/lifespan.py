from contextlib import asynccontextmanager

from fastapi import FastAPI

from backend.api.knowledge_mcp import KnowledgeMcp
from backend.infrastructure.database import postgres_manager
from backend.infrastructure.observability import logger
from backend.infrastructure.storage import close_async_redis_client
from backend.services.identity_service import verify_required_auth_settings
from backend.services.model_service.service import (
    ensure_builtin_model_providers,
    refresh_model_list_cache,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    verify_required_auth_settings()

    # 业务表、LangGraph 迁移和固定 Agent 注册由 ARQ worker startup 单点确保。
    await postgres_manager.initialize()
    try:
        async with postgres_manager.get_async_session_context() as db:
            await ensure_builtin_model_providers(db)
            if not await refresh_model_list_cache(
                db,
                raise_on_database_error=True,
            ):
                logger.warning("Provider 已补齐，但启动时模型列表缓存预热失败。")
        app.state.knowledge_mcp = KnowledgeMcp()
        async with app.state.knowledge_mcp.manager.run():
            logger.info("FastAPI 服务已启动。")
            yield
    finally:
        await close_async_redis_client()
        await postgres_manager.dispose()
        logger.info("FastAPI 服务已关闭。")
