import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.store.postgres import AsyncPostgresStore, PoolConfig
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from backend.configs.config import config
from backend.infrastructure.database.schema import require_schema_head
from backend.infrastructure.observability.logger import logger

_NOT_INITIALIZED_MSG = "PostgreManger is not initialized."


class PostgreManger:
    """PostgreSQL 运行时资源的唯一管理者。
    """

    def __init__(self) -> None:
        # engine 与 session_maker 通过 get_engine() / get_session_maker() 懒加载，不外部注入。
        self.engine: AsyncEngine | None = None
        self.session_maker: async_sessionmaker[AsyncSession] | None = None
        self.langgraph_store: AsyncPostgresStore | None = None
        self.langgraph_checkpointer: AsyncPostgresSaver | None = None
        self.langgraph_pool: AsyncConnectionPool | None = None
        self._langgraph_resource_stack: AsyncExitStack | None = None
        # 初始化标记，防止重复初始化，并作为依赖方法的显式前置条件。
        self.initialized: bool = False

    def get_engine(self) -> AsyncEngine:
        """复用或创建 SQLAlchemy async engine。"""
        if self.engine is not None:
            return self.engine
        if not config.database_url:
            raise RuntimeError("Missing DATABASE_URL")
        self.engine = create_async_engine(
            config.database_url,
            echo=False,
            json_serializer=lambda obj: json.dumps(obj, ensure_ascii=False),
            json_deserializer=json.loads,
            pool_pre_ping=True,
            pool_recycle=1800,
            pool_size=10,
            max_overflow=20,
        )
        return self.engine

    def get_session_maker(self) -> async_sessionmaker[AsyncSession]:
        """复用或创建 async session factory。"""
        if self.session_maker is None:
            self.session_maker = async_sessionmaker(
                self.get_engine(),
                expire_on_commit=False,
                class_=AsyncSession,
            )
        return self.session_maker

    async def initialize(self) -> None:
        """统一启动入口资源准备"""
        if self.initialized:
            return

        resource_stack = AsyncExitStack()
        await resource_stack.__aenter__()
        try:
            langgraph_database_url = config.langgraph_database_url
            if not langgraph_database_url:
                raise RuntimeError("Missing LANGGRAPH_DATABASE_URL")

            engine = self.get_engine()
            resource_stack.push_async_callback(engine.dispose)
            async with engine.connect() as connection:
                await connection.run_sync(require_schema_head)
            self.get_session_maker()

            store_pool_config = PoolConfig(min_size=1, max_size=10)
            langgraph_store = await resource_stack.enter_async_context(
                AsyncPostgresStore.from_conn_string(
                    langgraph_database_url,
                    pool_config=store_pool_config,
                )
            )
            # 共享一个有界连接池，但每次构图独享 saver，
            # 避免全局 Agent 缓存让不同用户的 checkpoint I/O 串行化。
            langgraph_pool = AsyncConnectionPool(
                conninfo=langgraph_database_url,
                min_size=1,
                max_size=10,
                open=False,
                kwargs={
                    "autocommit": True,
                    "prepare_threshold": 0,
                    "row_factory": dict_row,
                },
            )
            resource_stack.push_async_callback(langgraph_pool.close)
            await langgraph_pool.open()
            langgraph_checkpointer = AsyncPostgresSaver(langgraph_pool)
        except asyncio.CancelledError:
            await resource_stack.aclose()
            self._reset_resource_references()
            raise
        except Exception:
            logger.exception('PostgreSQL 运行时资源初始化失败')
            try:
                await resource_stack.aclose()
            except Exception:
                logger.exception('PostgreSQL 初始化失败后的资源清理失败')
            self._reset_resource_references()
            raise

        self.langgraph_store = langgraph_store
        self.langgraph_checkpointer = langgraph_checkpointer
        self.langgraph_pool = langgraph_pool
        self._langgraph_resource_stack = resource_stack
        self.initialized = True

    def get_langgraph_store(self) -> AsyncPostgresStore:
        '''获取当前进程已初始化的 LangGraph Store。'''

        if not self.initialized or self.langgraph_store is None:
            raise RuntimeError(_NOT_INITIALIZED_MSG)
        return self.langgraph_store

    def get_langgraph_checkpointer(self) -> AsyncPostgresSaver:
        '''为本次构图创建独立 Checkpointer，共享连接池而不共享实例锁。'''

        if not self.initialized or self.langgraph_pool is None:
            raise RuntimeError(_NOT_INITIALIZED_MSG)
        return AsyncPostgresSaver(self.langgraph_pool)

    @asynccontextmanager
    async def get_async_session_context(self) -> AsyncGenerator[AsyncSession]:
        """提供 async session 上下文，退出时自动提交。"""
        if not self.initialized:
            raise RuntimeError(_NOT_INITIALIZED_MSG)
        async with self.get_session_maker()() as session:
            yield session
            await session.commit()

    async def dispose(self) -> None:
        """释放所有持有的资源，并重置到未初始化状态。"""
        resource_stack = self._langgraph_resource_stack
        engine = self.engine
        try:
            if resource_stack is not None:
                await resource_stack.aclose()
            elif engine is not None:
                await engine.dispose()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception('PostgreSQL 运行时资源释放失败')
            raise
        finally:
            self._reset_resource_references()

    def _reset_resource_references(self) -> None:
        '''清空当前进程持有的 PostgreSQL 资源引用。'''

        self.langgraph_store = None
        self.langgraph_checkpointer = None
        self.langgraph_pool = None
        self._langgraph_resource_stack = None
        self.engine = None
        self.session_maker = None
        self.initialized = False


postgres_manager = PostgreManger()
