"""个人设置的 HTTP、PostgreSQL 迁移、Redis 互斥与 Cube 操作。"""

import asyncio
import tempfile
import time
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
from alembic.migration import MigrationContext
from alembic.operations import Operations
from cubesandbox import Config as CubeConfig
from fastapi import FastAPI
from sqlalchemy import inspect, select

from backend.api.dependencies.auth import get_current_user
from backend.api.router.workspace.sandbox import router
from backend.configs import config
from backend.infrastructure.database import AgentRun, AgentSession, User, get_db
from backend.sandbox import operations, service
from backend.sandbox.providers.cube.cube_client import CubeClient
from backend.sandbox.providers.cube.provider_service import SandboxProviderService, scope_identity
from backend.sandbox.transport import ExecutionRequest
from backend.services.agent_service.models.sandbox_settings import SandboxOperation, SandboxSettings
from test.integration.services.sandbox_case import SandboxCase

PATH = "/api/sandbox/settings"
PREFERENCES = {"execute_seconds": 30, "idle_seconds": 250}


class SandboxSettingsTest(SandboxCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.configure(sandbox_provider="cube", sandbox_execute_timeout_seconds=180, sandbox_idle_timeout_seconds=600)
        self.users = {uid: User(uid=uid, email=uid + "@example.test", password_hash="unused") for uid in ("alice", "bob")}
        async with self.sessions.begin() as db:
            db.add_all(self.users.values())
            db.add(AgentSession(id=1, uid="alice", thread_id="t1", agent_id="agent", title="Test", workdir_path="personal"))
            await db.flush()
            db.add(AgentRun(id="r1", agent_session_id=1, uid="alice", thread_id="t1", agent_id="agent", agent_status="running"))
        self.user = self.users["alice"]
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
        async with self.sessions() as db:
            yield db
            await db.commit()

    async def migrate(self, *actions):
        revision = import_module("migrate.versions.0072_sandbox_settings")

        def apply(conn):
            with Operations.context(MigrationContext.configure(conn)):
                for action in actions:
                    getattr(revision, action)()
            return inspect(conn).get_table_names()

        async with self.engine.begin() as conn:
            return await conn.run_sync(apply)

    async def test_round_trip_is_private_and_applies_to_next_command(self):
        await self.migrate("downgrade", "upgrade")
        self.assertEqual((await self.api.get(PATH)).json()["idle_seconds"], 600)
        saved = await self.api.put(PATH, json=PREFERENCES)
        self.assertEqual(saved.status_code, 200)
        self.assertEqual((await self.api.get(PATH)).json(), {**PREFERENCES, "provider": "cube", "overridden": True, "max_execute_seconds": 180, "max_idle_seconds": 600})
        await self.migrate("upgrade")
        self.user = self.users["bob"]
        self.assertFalse((await self.api.get(PATH)).json()["overridden"])
        await self.api.delete(PATH)
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(SandboxSettings.uid)), "alice")
            workdir, limits = await service._session_settings(db, self.request)
            self.assertEqual((workdir, limits.execute_seconds, limits.idle_seconds), ("personal", 30, 250))
            with self.assertRaises(PermissionError):
                await service._session_settings(db, self.request.model_copy(update={"uid": "bob"}))
        self.user = self.users["alice"]
        config.sandbox_execute_timeout_seconds, config.sandbox_idle_timeout_seconds = 20, 120
        value = (await self.api.get(PATH)).json()
        self.assertEqual((value["execute_seconds"], value["idle_seconds"]), (20, 120))
        self.assertFalse((await self.api.delete(PATH)).json()["overridden"])
        self.assertEqual((await self.api.get(PATH)).json()["execute_seconds"], 20)
        tables = await self.migrate("downgrade")
        self.assertNotIn("sandbox_settings", tables)
        self.assertNotIn("sandbox_operation", tables)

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
        config.sandbox_provider = "docker"
        self.assertEqual((await self.api.put(PATH, json=PREFERENCES)).status_code, 422)
        saved = (await self.api.put(PATH, json={"execute_seconds": 7})).json()
        self.assertEqual((saved["execute_seconds"], saved["idle_seconds"], saved["max_idle_seconds"]), (7, None, None))
        status = (await self.api.get(PATH + "/status")).json()
        self.assertEqual(status["active_runs"], [{"id": "r1", "thread_id": "t1", "status": "running"}])
        self.user = self.users["bob"]
        self.assertEqual((await self.api.get(PATH + "/status")).json()["active_runs"], [])
        for action in ("disk-usage", "rebuild"):
            self.assertEqual((await self.api.post(PATH + "/" + "a" * 64 + "/" + action)).status_code, 409)

    async def consume(self, provider, call):
        async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
            task = tasks.create_task(call)
            while not task.done():
                if await operations.consume_operation(provider, {}):
                    self.assertFalse(await operations.consume_operation(provider, {}))
                    break
                await asyncio.sleep(0.01)
        return task.result()

    async def test_claim_once_rechecks_busy_and_sanitizes_errors(self):
        socket = Path(self.enterContext(tempfile.TemporaryDirectory())) / "private.sock"
        remote = CubeClient(
            CubeConfig(), master_url="http://cube", node_id="test",
            http_client=httpx.Client(transport=httpx.HTTPTransport(uds=str(socket))),
        )
        provider = SandboxProviderService(client=remote)
        self.addAsyncCleanup(provider.shutdown_async)
        self.assertEqual((await self.api.post(PATH + "/" + "a" * 64 + "/rebuild")).status_code, 409)

        async def check(action, error):
            async def submit():
                with self.assertRaises(BlockingIOError if error == "busy" else RuntimeError):
                    await operations.request_operation("alice", action, "a" * 64)

            await self.consume(provider, submit())
            async with self.sessions() as db:
                record = await db.get(SandboxOperation, "alice")
                self.assertEqual(record.result, {"error": error})

        await check("rebuild", "busy")
        await check("status", "unavailable")
        async with self.sessions.begin() as db:
            record = await db.get(SandboxOperation, "alice")
            record.expires_at = datetime.now(UTC) - timedelta(seconds=1)
            record.claimed = False
        self.assertFalse(await operations.consume_operation(provider, {}))
        async with self.sessions.begin() as db:
            (await db.get(User, self.user.id)).is_active = False
            (await db.get(AgentRun, "r1")).agent_status = "completed"
        await check("rebuild", "unavailable")

    async def test_cube_status_and_control_with_remote_inventory(self):
        async with self.sessions.begin() as db:
            (await db.get(AgentRun, "r1")).agent_status = "completed"
        remote = MagicMock()
        provider = SandboxProviderService(client=remote)
        self.addAsyncCleanup(provider.shutdown_async)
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
            return await self.consume(provider, self.api.request(method, PATH + suffix))

        status = (await request("GET", "/status")).json()
        self.assertNotIn("secret", str(status))
        instance, = status["instances"]
        self.assertEqual(instance["state"], "paused")
        remote.connect.assert_not_called()
        remote.info.assert_called_once_with("vm")
        remote.info.return_value.update(state="running", endAt=time.time() + 120)
        with provider._creation_lock(scope_identity("alice", "t1")):
            running = (await request("GET", "/status")).json()
        self.assertTrue(running["busy"])
        self.assertEqual(running["active_operations"], 1)
        self.assertGreater(running["instances"][0]["idle_seconds_left"], 0)
        base = "/" + instance["generation"]
        self.assertEqual((await request("POST", base + "/disk-usage")).json(), {"used_bytes": 500, "available_bytes": 480})
        remote.connect.assert_called_once_with("vm", 600)
        self.assertEqual((await request("POST", "/" + "a" * 64 + "/rebuild")).status_code, 409)
        self.user = self.users["bob"]
        self.assertEqual((await request("POST", base + "/rebuild")).status_code, 409)
        self.user = self.users["alice"]
        remote.delete.assert_not_called()
        with self.assertRaises(BlockingIOError):
            provider.manage_environment("alice", instance["generation"], "rebuild", 600, time.time() - 1)
        remote.delete.assert_not_called()
        self.assertEqual((await request("POST", base + "/rebuild")).status_code, 204)
        remote.delete.assert_called_once_with("vm")
