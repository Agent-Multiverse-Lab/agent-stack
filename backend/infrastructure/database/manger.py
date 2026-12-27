import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.store.postgres import AsyncPostgresStore, PoolConfig
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.sql import text

from backend.configs.config import config
from backend.infrastructure.observability.logger import logger

from .base import Base

_NOT_INITIALIZED_MSG = "PostgreManger is not initialized."

# 跨进程串行化 Checkpointer 建表：API、Worker 同时启动时只允许一个进程执行 setup。
_CHECKPOINT_SETUP_ADVISORY_LOCK = 94721802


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
        self._langgraph_dsn: str = ""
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
        self._langgraph_dsn = langgraph_database_url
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

    async def setup_langgraph_persistence(self) -> None:
        '''创建或迁移 LangGraph Store 与 Checkpointer 表。

        Checkpointer 建表由 PostgreSQL advisory lock 串行化，API 与 Worker
        同时启动时不会互相竞争建表。
        '''

        checkpointer = self.get_langgraph_checkpointer()
        await self.get_langgraph_store().setup()
        async with await AsyncConnection.connect(self._langgraph_dsn, autocommit=True) as lock_connection:
            await lock_connection.execute(
                "SELECT pg_advisory_lock(%s)", (_CHECKPOINT_SETUP_ADVISORY_LOCK,)
            )
            try:
                await checkpointer.setup()
            finally:
                await lock_connection.execute(
                    "SELECT pg_advisory_unlock(%s)", (_CHECKPOINT_SETUP_ADVISORY_LOCK,)
                )

    async def ensure_tables_exist(self) -> None:
        """创建缺失表，并补充 Agent Run 的非破坏性类型字段。"""
        if not self.initialized:
            raise RuntimeError(_NOT_INITIALIZED_MSG)
        async with self.get_engine().begin() as connection:
            # 旧库必须先原地升级，避免 create_all 创建一套与历史消息脱节的空表。
            if await connection.scalar(text("SELECT to_regclass('conversation') IS NOT NULL")):
                raise RuntimeError("检测到旧会话表，请先执行 alembic upgrade head 完成 0039_agent_session 迁移")
            # create_all 可以新建 agent_turn，但不会为既有 agent_run 添加 turn_id。
            if await connection.scalar(text(
                "SELECT to_regclass('agent_session') IS NOT NULL "
                "AND to_regclass('agent_run') IS NOT NULL AND to_regclass('agent_turn') IS NULL"
            )):
                raise RuntimeError("缺少 Agent Turn 结构，请先执行 alembic upgrade head 完成 0040_agent_turn 迁移")
            if await connection.scalar(text("SELECT to_regclass('subagent_session_relation') IS NOT NULL")):
                raise RuntimeError("检测到旧会话关系表，请先执行 alembic upgrade head 完成 0043_peer_agents 迁移")
            # 旧库若先 create_all，会建出触发表却漏掉 Run 列，随后 0052 也将无法升级。
            if await connection.scalar(text(
                "SELECT to_regclass('agent_run') IS NOT NULL "
                "AND to_regclass('agent_turn') IS NOT NULL AND to_regclass('agent_schedule_occurrence') IS NULL"
            )):
                raise RuntimeError("缺少执行恢复结构，请先执行 alembic upgrade head 完成 0051 和 0052 迁移")
            if await connection.scalar(text(
                "SELECT to_regclass('docker_sandbox') IS NOT NULL AND to_regclass('docker_command') IS NULL"
            )):
                raise RuntimeError("缺少 Docker 命令登记表，请先执行 alembic upgrade head 完成 0056_docker_commands 迁移")
            if await connection.scalar(text("SELECT to_regclass('agent_session') IS NOT NULL")):
                if not await connection.scalar(text(
                    "SELECT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = to_regclass('agent_session') "
                    "AND attname = 'queue_paused' AND NOT attisdropped)"
                )):
                    raise RuntimeError("缺少协作队列暂停字段，请先执行 alembic upgrade head 完成 0053_cooperation_queue_pause 迁移")
                for table, column in (("agent_session", "workdir_path"), ("project", "workdir_path"), ("project", "managed")):
                    if not await connection.scalar(text(
                        f"SELECT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = to_regclass('{table}') "
                        f"AND attname = '{column}' AND NOT attisdropped)"
                    )):
                        raise RuntimeError("缺少工作目录字段，请先执行 alembic upgrade head 完成 0057_workspace_binding 迁移")
            if await connection.scalar(text(
                "SELECT to_regclass('skill') IS NOT NULL AND to_regclass('skill_version') IS NULL"
            )):
                raise RuntimeError("缺少技能历史版本表，请先执行 alembic upgrade head 完成 0058_skill_versions 迁移")
            new_directory = await connection.scalar(text("SELECT to_regclass('department') IS NULL"))
            if await connection.scalar(text("SELECT to_regclass('knowledge_identity') IS NOT NULL")):
                if new_directory or not await connection.scalar(text(
                    "SELECT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = to_regclass('knowledge_identity') "
                    "AND attname = 'is_department_admin' AND NOT attisdropped)"
                )):
                    raise RuntimeError("缺少部门授权结构，请先执行 alembic upgrade head 完成 0071_departments 迁移")
            # create_all 不会为既有 user 表补列。提前创建 APP 表还会阻塞 0066 的正式迁移。
            if await connection.scalar(text("SELECT to_regclass('\"user\"') IS NOT NULL")):
                if not await connection.scalar(text(
                    "SELECT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = to_regclass('\"user\"') "
                    "AND attname = 'is_app_user' AND NOT attisdropped)"
                )):
                    raise RuntimeError("缺少应用终端身份字段，请先执行 alembic upgrade head 完成 0066_api_apps 迁移")
            await connection.run_sync(
                lambda sync_connection: Base.metadata.create_all(
                    bind=sync_connection,
                    checkfirst=True,
                )
            )
            if new_directory:
                await connection.execute(text("INSERT INTO department (name) VALUES ('默认部门')"))
            await connection.execute(
                text(
                    "ALTER TABLE agent_run "
                    "ADD COLUMN IF NOT EXISTS run_type VARCHAR(32) "
                    "NOT NULL DEFAULT 'chat'"
                )
            )
            # 历史类型回填由 Alembic 0005 执行一次。启动时不能按 Agent.role
            # 重算已有 Run，否则会覆盖 resume 等运行语义及历史记录。
            await connection.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_agent_run_run_type "
                    "ON agent_run (run_type)"
                )
            )
            # 租约字段：旧库启动时补齐，Alembic 0019 负责正式迁移。
            await connection.execute(
                text(
                    "ALTER TABLE agent_run "
                    "ADD COLUMN IF NOT EXISTS heartbeat_at TIMESTAMPTZ"
                )
            )
            await connection.execute(
                text(
                    "ALTER TABLE agent_run "
                    "ADD COLUMN IF NOT EXISTS lease_expires_at TIMESTAMPTZ"
                )
            )
            await connection.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_agent_run_lease "
                    "ON agent_run (agent_status, lease_expires_at)"
                )
            )
            # 消息审计索引：旧库启动时补齐，Alembic 0021 负责正式迁移。
            await connection.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_message_run_operation "
                    "ON message (agent_run_id, operation_id)"
                )
            )

    async def create_tables(self) -> None:
        """兼容旧调用；实际执行非破坏性的表存在性检查。"""
        await self.ensure_tables_exist()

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
        self._langgraph_dsn = ""
        self.engine = None
        self.session_maker = None
        self.initialized = False


postgres_manager = PostgreManger()
