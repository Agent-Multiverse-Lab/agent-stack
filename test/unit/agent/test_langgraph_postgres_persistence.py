from __future__ import annotations

import inspect
import unittest
from contextlib import asynccontextmanager
from unittest import mock

import backend.infrastructure.database.manger as manager_module
from backend.configs.config import Config
from backend.infrastructure.database.manger import PostgreManger
from backend.services.agent_service.buildin.leader.agent import LeaderAgent
from backend.services.agent_service.buildin.subagents.subagent_graph import SubAgentGraph

_DATABASE_URL = 'postgresql+asyncpg://user:p%40ss@db:5432/app'
_LANGGRAPH_DATABASE_URL = 'postgresql://user:p%40ss@db:5432/app'


class _FakeEngine:
    '''记录数据库引擎释放行为。'''

    def __init__(self, events: list[str]) -> None:
        self.dispose = mock.AsyncMock(
            side_effect=lambda: events.append('dispose:engine')
        )


class _FakePool:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    async def open(self) -> None:
        self.events.append('open:pool')

    async def close(self) -> None:
        self.events.append('close:pool')


@asynccontextmanager
async def _resource_context(
    resource: object,
    events: list[str],
    name: str,
):
    '''构造记录进入和退出顺序的异步资源上下文。'''

    events.append(f'enter:{name}')
    try:
        yield resource
    finally:
        events.append(f'exit:{name}')


class LangGraphPostgresPersistenceTest(unittest.IsolatedAsyncioTestCase):
    '''验证 LangGraph PostgreSQL 显式配置、生命周期和接线。'''

    @staticmethod
    def _create_manager(events: list[str]) -> tuple[PostgreManger, _FakeEngine]:
        '''创建不连接真实数据库的 manager。'''

        manager = PostgreManger()
        engine = _FakeEngine(events)
        manager.engine = engine  # type: ignore[assignment]
        manager.session_maker = mock.sentinel.session_maker
        return manager, engine

    def test_langgraph_database_url_is_explicit(self) -> None:
        '''SQLAlchemy 与 LangGraph 分别读取显式配置的连接串。'''

        settings = Config(
            _env_file=None,
            database_url=_DATABASE_URL,
            langgraph_database_url=_LANGGRAPH_DATABASE_URL,
        )

        self.assertEqual(settings.database_url, _DATABASE_URL)
        self.assertEqual(
            settings.langgraph_database_url,
            _LANGGRAPH_DATABASE_URL,
        )

    async def test_process_resources_are_reused_and_closed_in_reverse_order(
        self,
    ) -> None:
        '''进程复用连接池，每次构图独立创建 Saver；建表由锁保护。'''

        events: list[str] = []
        manager, engine = self._create_manager(events)
        pool = _FakePool(events)
        store = mock.Mock(setup=mock.AsyncMock())

        async def execute_lock_sql(sql, params):
            self.assertEqual(params, (manager_module._CHECKPOINT_SETUP_ADVISORY_LOCK,))
            events.append(sql)

        lock_connection = mock.Mock(execute=execute_lock_sql)

        with self.assertRaisesRegex(RuntimeError, 'is not initialized'):
            manager.get_langgraph_store()
        with self.assertRaisesRegex(RuntimeError, 'is not initialized'):
            manager.get_langgraph_checkpointer()

        with (
            mock.patch.object(
                manager_module.config,
                'langgraph_database_url',
                _LANGGRAPH_DATABASE_URL,
            ),
            mock.patch.object(
                manager_module.AsyncPostgresStore,
                'from_conn_string',
                return_value=_resource_context(store, events, 'store'),
            ) as store_factory,
            mock.patch.object(
                manager_module, 'AsyncConnectionPool', return_value=pool,
            ) as pool_factory,
            mock.patch.object(
                manager_module.AsyncPostgresSaver, 'setup',
                side_effect=lambda: events.append('setup:checkpointer'),
            ),
            mock.patch.object(
                manager_module.AsyncConnection, 'connect',
                return_value=_resource_context(lock_connection, events, 'lock'),
            ) as connect,
        ):
            await manager.initialize()
            await manager.initialize()
            first = manager.get_langgraph_checkpointer()
            second = manager.get_langgraph_checkpointer()
            self.assertIsNot(first, second)
            self.assertIs(first.conn, pool)
            self.assertIs(second.conn, pool)
            await manager.setup_langgraph_persistence()

        store_factory.assert_called_once_with(
            _LANGGRAPH_DATABASE_URL,
            pool_config={'min_size': 1, 'max_size': 10},
        )
        pool_factory.assert_called_once()
        self.assertEqual(pool_factory.call_args.kwargs['conninfo'], _LANGGRAPH_DATABASE_URL)
        store.setup.assert_awaited_once_with()
        connect.assert_awaited_once_with(_LANGGRAPH_DATABASE_URL, autocommit=True)

        await manager.dispose()

        self.assertEqual(
            events,
            [
                'enter:store',
                'open:pool',
                'enter:lock',
                'SELECT pg_advisory_lock(%s)',
                'setup:checkpointer',
                'SELECT pg_advisory_unlock(%s)',
                'exit:lock',
                'close:pool',
                'exit:store',
                'dispose:engine',
            ],
        )
        engine.dispose.assert_awaited_once_with()
        self.assertFalse(manager.initialized)

    async def test_failed_checkpointer_creation_releases_open_resources(
        self,
    ) -> None:
        '''构造 Saver 失败时按逆序释放已打开的连接池、Store 和 engine。'''

        events: list[str] = []
        manager, engine = self._create_manager(events)
        pool = _FakePool(events)
        with (
            mock.patch.object(
                manager_module.config,
                'langgraph_database_url',
                _LANGGRAPH_DATABASE_URL,
            ),
            mock.patch.object(
                manager_module.AsyncPostgresStore,
                'from_conn_string',
                return_value=_resource_context(object(), events, 'store'),
            ),
            mock.patch.object(
                manager_module, 'AsyncConnectionPool', return_value=pool,
            ),
            mock.patch.object(
                manager_module, 'AsyncPostgresSaver', side_effect=RuntimeError('checkpointer failed'),
            ) as checkpointer_factory,
            mock.patch.object(manager_module.logger, 'exception'),
        ):
            with self.assertRaisesRegex(RuntimeError, 'checkpointer failed'):
                await manager.initialize()

        checkpointer_factory.assert_called_once_with(pool)
        self.assertEqual(
            events,
            [
                'enter:store',
                'open:pool',
                'close:pool',
                'exit:store',
                'dispose:engine',
            ],
        )
        engine.dispose.assert_awaited_once_with()
        self.assertFalse(manager.initialized)

    def test_all_concrete_agents_bind_store_and_checkpointer(self) -> None:
        '''两个真实 create_agent 调用点同时注入两个组件。'''

        methods = (
            LeaderAgent._build_agent,
            SubAgentGraph._build_agent,
        )
        for method in methods:
            with self.subTest(method=method.__qualname__):
                source = inspect.getsource(method)
                self.assertIn('store=self.get_store()', source)
                self.assertIn(
                    'checkpointer=self.get_checkpointer()',
                    source,
                )


if __name__ == '__main__':
    unittest.main()
