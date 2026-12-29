"""MCP 目录只读 Worker 的脱敏发现结果，不为展示连接服务。"""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from redis.exceptions import RedisError

from backend.api.dependencies.auth import get_current_user
from backend.api.router.agents import management
from backend.infrastructure.database import get_db
from backend.services.extension_service.mcp import catalog, service

PATH = "/api/agent/settings/mcp/catalog"


class McpCatalogTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = FastAPI()
        self.app.include_router(management.agent_router, prefix="/api")
        self.app.dependency_overrides[get_db] = lambda: object()
        self.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(uid="viewer")
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test",
        ))
        self.agents = self.enterContext(patch.object(management.AgentRepository, "list_agents", return_value=[]))
        self.redis = AsyncMock()
        self.redis.get.return_value = None
        self.pool = self.enterContext(patch.object(catalog, "get_async_redis_client", return_value=self.redis))
        self.load = self.enterContext(patch.object(service, "_load_server_tools"))
        self.mcp = self.enterContext(patch.object(service, "get_mcp_client"))
        self.connections = {
            "search": {"transport": "sse", "url": "https://private.invalid", "headers": {"Authorization": "private-token"}},
            "docs": {"transport": "streamable_http", "session_kwargs": {"auth": "private-auth"}},
        }
        self.enterContext(patch.multiple(
            service, _CONNECTIONS=self.connections, _SERVER_ERRORS={}, _CONFIG_ERRORS={},
            _TOOLS={}, _TOOL_ROUTES={}, _TOOLS_LOADED=False, _DISCOVERY=None, _NEXT_CACHE_CHECK=0,
        ))

    async def test_requires_authentication_and_skips_empty_deployment(self):
        user = self.app.dependency_overrides.pop(get_current_user)
        self.assertEqual((await self.client.get(PATH)).status_code, 401)
        self.app.dependency_overrides[get_current_user] = user
        self.connections.clear()
        self.assertEqual((await self.client.get(PATH)).json(), {"servers": [], "discovered_at": None})
        self.pool.assert_not_awaited()
        self.agents.assert_not_awaited()
        self.load.assert_not_awaited()

    async def test_assignments_match_runtime_including_disabled_and_stale_choices(self):
        def agent(name, mcps, enabled=True):
            return SimpleNamespace(
                slug=name, name=name, enabled=enabled, agent_config={"mcps": mcps, "system_prompt": "private-prompt"},
            )

        self.agents.return_value = [
            agent("all", []), agent("limited", [" docs ", "docs", "missing"], False), agent("stale", ["missing"]),
        ]
        response = await self.client.get(PATH)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("private", response.text)
        self.agents.assert_awaited_once_with(include_disabled=True)
        docs, search = response.json()["servers"]
        self.assertEqual([docs["name"], search["name"]], ["docs", "search"])
        self.assertEqual([docs["transport"], search["transport"]], ["streamable_http", "sse"])
        common = {"id": "all", "name": "all", "enabled": True, "all_servers": True}
        self.assertEqual(docs["agents"], [common, {"id": "limited", "name": "limited", "enabled": False, "all_servers": False}])
        self.assertEqual(search["agents"], [common])
        self.mcp.assert_not_called()
        self.load.assert_not_awaited()
        self.redis.set.assert_not_awaited()

    async def test_worker_shares_only_registered_identifiers_with_a_cold_api(self):
        tool = SimpleNamespace(name="docs_read", description="private-description")
        self.load.side_effect = [
            ("search", (), "private-failure"),
            ("docs", (tool, tool, SimpleNamespace(name="docs_?token=private")), None),
        ]
        await service.get_mcp_tools()
        key, data = self.redis.set.await_args.args
        self.assertNotIn("private", key + data)
        self.redis.get.return_value = data.encode()
        # 模拟 API 进程没有 Worker 的进程内缓存。
        with patch.multiple(service, _DISCOVERY=None, _TOOLS={}, _TOOL_ROUTES={}, _TOOLS_LOADED=False, _SERVER_ERRORS={}):
            result = (await self.client.get(PATH)).json()
        self.redis.get.assert_awaited_once_with(key)
        self.assertIsNotNone(result["discovered_at"])
        docs, search = result["servers"]
        self.assertEqual(docs["tools"], ["docs_read"])
        self.assertTrue(docs["discovery_failed"])
        self.assertEqual(search["tools"], [])
        self.assertTrue(search["discovery_failed"])
        self.assertEqual(self.load.await_count, 2)
        self.mcp.assert_not_called()
        self.connections["search"]["headers"]["Authorization"] = "rotated"
        await self.client.get(PATH)
        self.assertNotEqual(self.redis.get.await_args.args[0], key)

    async def test_cache_recovery_reuses_discovery_without_overwriting_another_worker(self):
        tool = SimpleNamespace(name="docs_read")
        self.load.side_effect = [("search", (), None), ("docs", (tool,), None)]
        self.redis.set.side_effect = [RedisError("offline"), True]
        with patch.object(service, "monotonic", side_effect=[1, 2, 400, 400]):
            self.assertEqual(await service.get_mcp_tools(["docs"]), (tool,))
            self.assertEqual(await service.get_mcp_tools(["search"]), ())
            self.redis.set.assert_awaited_once()
            await service.get_mcp_tools()
        first, retry = self.redis.set.await_args_list
        self.assertEqual(first.args, retry.args)
        self.assertGreater(first.kwargs["ex"], 0)
        self.assertFalse(first.kwargs["nx"])
        self.assertTrue(retry.kwargs["nx"])
        self.assertEqual(self.load.await_count, 2)

    async def test_unavailable_or_invalid_cache_does_not_start_discovery(self):
        self.redis.get.side_effect = [
            RedisError("private-error"), b"invalid",
            b'{"discovered_at":"2026-01-01T00:00:00Z","tools":{"search":[],"docs":["docs_?private"]},"failed":[]}',
        ]
        for _ in range(3):
            response = await self.client.get(PATH)
            self.assertNotIn("private", response.text)
            self.assertIsNone(response.json()["discovered_at"])
            self.assertEqual([s["tools"] for s in response.json()["servers"]], [[], []])
        self.load.assert_not_awaited()
        self.mcp.assert_not_called()
