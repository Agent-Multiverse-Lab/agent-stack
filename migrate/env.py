from __future__ import annotations

import asyncio

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

import backend.infrastructure.database.models  # noqa: F401
from backend.configs import config as app_config
from backend.infrastructure.database.base import Base
from backend.infrastructure.database.schema import LANGGRAPH_TABLES

target_metadata = Base.metadata

# 同库部署时，检查点和 Store 的迁移由 LangGraph 的 setup 管理。
_LANGGRAPH_TABLES = LANGGRAPH_TABLES | {"store_vectors", "vector_migrations"}


def _include_name(name, type_, parent_names):
    return type_ != "table" or name not in _LANGGRAPH_TABLES


def run_migrations_offline() -> None:
    """在不创建数据库连接的情况下生成迁移 SQL。"""

    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """通过异步数据库连接执行迁移。"""

    # 支持调用方在隔离的 schema 和现有事务中执行相同的迁移链。
    connection = context.config.attributes.get("connection")
    if connection is None:
        asyncio.run(_run_async_migrations())
    else:
        _run_migrations(connection)


async def _run_async_migrations() -> None:
    """创建 Alembic 专用连接并运行同步迁移上下文。"""

    connectable = create_async_engine(
        _database_url(),
        poolclass=pool.NullPool,
    )
    try:
        async with connectable.connect() as connection:
            await connection.run_sync(_run_migrations)
    finally:
        await connectable.dispose()


def _run_migrations(connection: Connection) -> None:
    """把 Alembic 迁移绑定到当前数据库连接。"""

    context.configure(
        connection=connection,
        include_name=_include_name,
        target_metadata=target_metadata,
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def _database_url() -> str:
    """读取当前项目配置中的 PostgreSQL 地址。"""

    if not app_config.database_url:
        raise RuntimeError("缺少 DATABASE_URL")
    return app_config.database_url


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
