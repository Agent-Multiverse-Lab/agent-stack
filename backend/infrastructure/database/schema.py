"""部署时升级和校验 PostgreSQL 表，业务进程启动时只检查版本。"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.store.postgres import AsyncPostgresStore
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncEngine

from .base import Base

_MIGRATIONS = Path(__file__).resolve().parents[3] / "migrate"
_APP_INIT_LOCK = 94721801
_LANGGRAPH_SETUP_LOCK = 94721802
_LOCK_RETRY_SECONDS = 0.5
LANGGRAPH_TABLES = frozenset({
    "checkpoint_migrations", "checkpoints", "checkpoint_blobs", "checkpoint_writes",
    "store", "store_migrations",
})


@asynccontextmanager
async def schema_migration_lock(engine: AsyncEngine) -> AsyncIterator[None]:
    """跨阶段持有会话锁，同库部署时避免长事务阻塞 LangGraph 并发建索引。"""
    # 阻塞式 pg_advisory_lock 的等待者也会持有快照，妨碍持锁方 CREATE INDEX CONCURRENTLY。
    async with engine.connect() as connection:
        await connection.execution_options(isolation_level="AUTOCOMMIT")
        while not await connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": _APP_INIT_LOCK}):
            await asyncio.sleep(_LOCK_RETRY_SECONDS)
        try:
            yield
        finally:
            await connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": _APP_INIT_LOCK})


def require_schema_head(connection: Connection) -> None:
    head = ScriptDirectory(str(_MIGRATIONS)).get_current_head()
    current = MigrationContext.configure(connection).get_current_heads()
    if current != (head,):
        raise RuntimeError(
            f"业务库版本 {current or '未登记'} 与代码版本 {head} 不一致。"
            "请先运行 app-init（python -m backend.bootstrap.app），旧迁移链请按开发指南切换基线。"
        )


def upgrade_schema(connection: Connection) -> None:
    """在当前连接上执行 Alembic，核对实际表，避免版本正确却缺表。"""
    settings = Config(attributes={"connection": connection})
    settings.set_main_option("script_location", str(_MIGRATIONS))
    command.upgrade(settings, "head")
    require_schema_head(connection)
    missing = set(Base.metadata.tables) - set(inspect(connection).get_table_names())
    if missing:
        raise RuntimeError(f"业务库缺少表 {', '.join(sorted(missing))}")


async def setup_langgraph_persistence(dsn: str) -> None:
    """LangGraph 可以单独部署，使用该库的专用连接持锁，关闭连接时释放。"""
    async with await AsyncConnection.connect(dsn, autocommit=True, row_factory=dict_row) as connection:
        while True:
            cursor = await connection.execute("SELECT pg_try_advisory_lock(%s) AS locked", (_LANGGRAPH_SETUP_LOCK,))
            if (await cursor.fetchone())["locked"]:
                break
            await asyncio.sleep(_LOCK_RETRY_SECONDS)
        await AsyncPostgresStore(connection).setup()
        await AsyncPostgresSaver(connection).setup()
        cursor = await connection.execute("SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = current_schema()")
        missing = LANGGRAPH_TABLES - {row["tablename"] for row in await cursor.fetchall()}
        if missing:
            raise RuntimeError(f"LangGraph 缺少表 {', '.join(sorted(missing))}")
