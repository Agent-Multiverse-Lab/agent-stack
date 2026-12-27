"""通过离线 HTTP、独立数据库事务和受控 Cube 客户端验证个人设置。"""

import asyncio
import time
import unittest
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session

from backend.api.dependencies.auth import get_current_user
from backend.api.router.workspace.sandbox import router
from backend.configs import config
from backend.infrastructure.database import AgentRun, AgentSession, User, get_db
from backend.sandbox import operations, service
from backend.sandbox.providers.cube.provider_service import SandboxProviderService
from backend.sandbox.transport import ExecutionRequest
from backend.services.agent_service.models.sandbox_settings import SandboxOperation, SandboxSettings
from test.support.schema import create_test_tables
from test.support.sqlite import AsyncSessionAdapter

PATH = "/api/sandbox/settings"
PREFERENCES = {"execute_seconds": 30, "idle_seconds": 250}


class SandboxSettingsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        self.migration = import_module("migrate.versions.0072_sandbox_settings")
        with self.engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            create_test_tables(conn)
            self.migration.downgrade()
            self.migration.upgrade()
        with Session(self.engine) as db:
            db.add_all(User(uid=uid, email=uid + "@example.test", password_hash="unused") for uid in ("alice", "bob"))
            db.add(AgentSession(id=1, uid="alice", thread_id="t1", agent_id="agent", title="Test", workdir_path="personal"))
            db.flush()
            db.add(AgentRun(id="r1", agent_session_id=1, uid="alice", thread_id="t1", agent_id="agent", agent_status="running"))
            db.commit()

        self.enterContext(patch.object(config, "sandbox_provider", "cube"))
        self.enterContext(patch.object(config, "sandbox_execute_timeout_seconds", 180))
        self.enterContext(patch.object(config, "sandbox_idle_timeout_seconds", 600))
        self.sessions = MagicMock(side_effect=self.begin)
        self.sessions.begin = self.begin
        self.enterContext(patch.object(operations, "get_session_maker", return_value=self.sessions))
        self.user = SimpleNamespace(uid="alice")
        self.app = FastAPI()
        self.app.include_router(router, prefix="/api")
        self.app.dependency_overrides[get_db] = self.database
        self.app.dependency_overrides[get_current_user] = lambda: self.user
        self.api = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test")
        self.addAsyncCleanup(self.api.aclose)
        self.request = ExecutionRequest(
            command_id="b" * 32, run_id="r1", thread_id="t1", uid="alice", owner="worker", command="pwd", timeout=90, skill_dir="agent",
        )

    async def database(self):
        with Session(self.engine, expire_on_commit=False) as db:
            yield AsyncSessionAdapter(db)
            db.commit()

    begin = asynccontextmanager(database)

    async def test_round_trip_is_private_and_applies_to_next_command(self):
        self.assertEqual((await self.api.get(PATH)).json()["idle_seconds"], 600)
        saved = await self.api.put(PATH, json=PREFERENCES)
        self.assertEqual(saved.status_code, 200)
        self.assertEqual((await self.api.get(PATH)).json(), {**PREFERENCES, "provider": "cube", "overridden": True, "max_execute_seconds": 180, "max_idle_seconds": 600})
        with self.engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            self.migration.upgrade()
        self.user.uid = "bob"
        self.assertFalse((await self.api.get(PATH)).json()["overridden"])
        await self.api.delete(PATH)
        with Session(self.engine) as db:
            self.assertEqual(db.scalar(select(SandboxSettings.uid)), "alice")
            workdir, limits = await service._session_settings(AsyncSessionAdapter(db), self.request)
            self.assertEqual((workdir, limits.execute_seconds, limits.idle_seconds), ("personal", 30, 250))
            with self.assertRaises(PermissionError):
                await service._session_settings(AsyncSessionAdapter(db), self.request.model_copy(update={"uid": "bob"}))
        provider = SandboxProviderService(client=MagicMock(), redis_client=MagicMock())
        provider.acquire_async = AsyncMock(return_value="vm")
        backend = MagicMock()
        backend.execute.return_value = SimpleNamespace(output="done", exit_code=0, truncated=False)
        provider.get = MagicMock(return_value=backend)
        with patch.object(service, "get_session_maker", return_value=self.sessions), patch.object(service, "_authorized", AsyncMock(return_value=True)):
            for requested, actual in [(90, 30), (10, 10)]:
                self.request.timeout = requested
                result = await service.execute(self.request, provider=provider, locks={}, claim=AsyncMock())
                self.assertEqual(result["output"], "done")
                self.assertEqual(provider.acquire_async.await_args.kwargs["idle_timeout"], 250)
                self.assertEqual(backend.execute.call_args.kwargs["timeout"], actual)
        self.user.uid = "alice"
        with patch.object(config, "sandbox_execute_timeout_seconds", 20), patch.object(config, "sandbox_idle_timeout_seconds", 120):
            value = (await self.api.get(PATH)).json()
            self.assertEqual((value["execute_seconds"], value["idle_seconds"]), (20, 120))
        self.assertFalse((await self.api.delete(PATH)).json()["overridden"])
        self.assertEqual((await self.api.get(PATH)).json()["execute_seconds"], 180)
        with self.engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            self.migration.downgrade()
            self.assertFalse(inspect(conn).has_table("sandbox_settings"))
            self.assertFalse(inspect(conn).has_table("sandbox_operation"))

    async def test_rejects_invalid_limits_other_owners_and_deployment_fields(self):
        await self.api.put(PATH, json=PREFERENCES)
        for extra in (
            *({"execute_seconds": value} for value in (False, "2", 1.5, 0, -1, 181, 2**31)),
            *({"idle_seconds": value} for value in (True, None, 190, 601)),
            {"uid": "bob"}, {"provider": "docker"}, {"workdir": "/tmp"}, {"api_key": "unused"}, {"env": {}},
        ):
            self.assertEqual((await self.api.put(PATH, json={**PREFERENCES, **extra})).status_code, 422, extra)
        self.assertEqual((await self.api.get(PATH)).json()["execute_seconds"], 30)
        self.app.dependency_overrides.pop(get_current_user)
        for method, suffix in [("GET", ""), ("PUT", ""), ("DELETE", ""), ("GET", "/status"), ("POST", "/" + "f" * 64 + "/rebuild")]:
            self.assertEqual((await self.api.request(method, PATH + suffix, json=PREFERENCES)).status_code, 401)

    async def test_ephemeral_status_and_preferences_do_not_leak_or_enable_cube(self):
        with patch.object(config, "sandbox_provider", "docker"):
            self.assertEqual((await self.api.put(PATH, json=PREFERENCES)).status_code, 422)
            saved = (await self.api.put(PATH, json={"execute_seconds": 7})).json()
            self.assertEqual((saved["execute_seconds"], saved["idle_seconds"], saved["max_idle_seconds"]), (7, None, None))
            status = (await self.api.get(PATH + "/status")).json()
            self.assertEqual(status["active_runs"], [{"id": "r1", "thread_id": "t1", "status": "running"}])
            self.user.uid = "bob"
            self.assertEqual((await self.api.get(PATH + "/status")).json()["active_runs"], [])
            for action in ("disk-usage", "rebuild"):
                self.assertEqual((await self.api.post(PATH + "/" + "a" * 64 + "/" + action)).status_code, 409)

    async def test_claim_once_rechecks_busy_and_sanitizes_errors(self):
        provider = MagicMock()
        provider.manage_environment.return_value = {"released": True}
        provider.user_environments.side_effect = RuntimeError("private data")
        with patch.object(operations, "request_operation", AsyncMock(return_value={})):
            self.assertEqual((await self.api.post(PATH + "/" + "a" * 64 + "/rebuild")).status_code, 409)

        for action, expected in [("rebuild", "busy"), ("status", "unavailable")]:
            task = asyncio.create_task(operations.request_operation("alice", action, "a" * 64))
            await asyncio.sleep(0)
            self.assertTrue(await operations.consume_operation(provider, {}))
            self.assertFalse(await operations.consume_operation(provider, {}))
            with self.assertRaises(BlockingIOError if expected == "busy" else RuntimeError):
                await task
            with Session(self.engine) as db:
                self.assertEqual(db.get(SandboxOperation, "alice").result, {"error": expected})
        provider.manage_environment.assert_not_called()
        with Session(self.engine) as db:
            record = db.get(SandboxOperation, "alice")
            record.expires_at = datetime.now(UTC) - timedelta(seconds=1)
            record.claimed = False
            db.commit()
        self.assertFalse(await operations.consume_operation(provider, {}))
        with Session(self.engine) as db:
            db.get(User, 1).is_active = False
            db.get(AgentRun, "r1").agent_status = "completed"
            db.commit()
        task = asyncio.create_task(operations.request_operation("alice", "rebuild", "a" * 64))
        await asyncio.sleep(0)
        self.assertTrue(await operations.consume_operation(provider, {}))
        with self.assertRaises(RuntimeError):
            await task
        provider.manage_environment.assert_not_called()

    async def test_cube_status_and_control_end_to_end(self):
        with Session(self.engine) as db:
            db.get(AgentRun, "r1").agent_status = "completed"
            db.commit()
        remote = MagicMock()
        provider = SandboxProviderService(client=remote, redis_client=MagicMock())
        provider._redis.lock.return_value.locked.return_value = False
        labels = {"app": "agent-stack", "scope": "user", "uid": "alice", "mounts_sha256": "digest"}
        remote.inventory.return_value = [
            {"sandbox_id": "vm", "labels": labels},
            {"sandbox_id": "other", "labels": {**labels, "uid": "bob"}},
            {"sandbox_id": "foreign", "labels": {**labels, "app": "foreign"}},
        ]
        remote.info.return_value = {"sandboxID": "vm", "metadata": labels, "state": "paused", "accessToken": "secret"}
        remote.find.return_value = remote.info.return_value
        remote.connect.return_value = remote.info.return_value
        remote.sandbox.return_value.commands.run.return_value = SimpleNamespace(exit_code=0, stdout="Size Used Avail\n1024 500 480\n")

        async def request(method, suffix):
            task = asyncio.create_task(self.api.request(method, PATH + suffix))
            for _ in range(100):
                await asyncio.sleep(0.005)
                if task.done() or await operations.consume_operation(provider, {}):
                    break
            return await task

        status = (await request("GET", "/status")).json()
        self.assertNotIn("secret", str(status))
        instance, = status["instances"]
        self.assertEqual(instance["state"], "paused")
        remote.connect.assert_not_called()
        remote.info.assert_called_once_with("vm")
        remote.info.return_value.update(state="running", endAt=time.time() + 120)
        provider._redis.lock.return_value.locked.return_value = True
        running = (await request("GET", "/status")).json()
        self.assertTrue(running["busy"])
        self.assertEqual(running["active_operations"], 1)
        self.assertGreater(running["instances"][0]["idle_seconds_left"], 0)
        provider._redis.lock.return_value.locked.return_value = False
        base = "/" + instance["generation"]
        self.assertEqual((await request("POST", base + "/disk-usage")).json(), {"used_bytes": 500, "available_bytes": 480})
        remote.connect.assert_called_once_with("vm", 600)
        self.assertEqual((await request("POST", "/" + "a" * 64 + "/rebuild")).status_code, 409)
        self.user.uid = "bob"
        self.assertEqual((await request("POST", base + "/rebuild")).status_code, 409)
        self.user.uid = "alice"
        remote.delete.assert_not_called()
        with self.assertRaises(BlockingIOError):
            provider.manage_environment("alice", instance["generation"], "rebuild", 600, time.time() - 1)
        remote.delete.assert_not_called()
        self.assertEqual((await request("POST", base + "/rebuild")).status_code, 204)
        remote.delete.assert_called_once_with("vm")
