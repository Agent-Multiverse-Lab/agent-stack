"""在业务进程启动前准备数据库和共享预设。"""

import asyncio

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

import backend.services.agent_service.buildin as agent
from backend.configs import config
from backend.infrastructure.database import postgres_manager
from backend.infrastructure.database.schema import schema_migration_lock, setup_langgraph_persistence, upgrade_schema
from backend.infrastructure.observability import logger
from backend.services.agent_service.library import discover_agents
from backend.services.agent_service.repositories import AgentRepository
from backend.services.model_service.service import ensure_builtin_model_providers


async def ensure_agents_exist(session: AsyncSession) -> None:
    """校验预设并补齐缺失的角色，保留已有配置。"""
    definitions = discover_agents().values()
    for definition in definitions:
        agent_class = agent.get_agent_class(definition.backend_id)
        definition.validate_context(agent_class.agent_context)
    repository = AgentRepository(session)
    for definition in definitions:
        await repository.ensure_agent(definition=definition)


async def initialize_app(engine: AsyncEngine, langgraph_database_url: str) -> None:
    if not langgraph_database_url:
        raise RuntimeError("Missing LANGGRAPH_DATABASE_URL")

    async with schema_migration_lock(engine):
        logger.info("app-init 升级并检查业务表")
        async with engine.begin() as connection:
            await connection.run_sync(upgrade_schema)

        logger.info("app-init 初始化并检查 LangGraph 表")
        await setup_langgraph_persistence(langgraph_database_url)

        logger.info("app-init 补齐内置模型供应商和 Agent")
        async with AsyncSession(engine, expire_on_commit=False) as session:
            await ensure_builtin_model_providers(session)
            await ensure_agents_exist(session)
            await session.commit()
    logger.info("app-init 初始化完成")


async def main() -> None:
    try:
        await initialize_app(postgres_manager.get_engine(), config.langgraph_database_url)
    finally:
        await postgres_manager.dispose()


if __name__ == "__main__":
    asyncio.run(main())
