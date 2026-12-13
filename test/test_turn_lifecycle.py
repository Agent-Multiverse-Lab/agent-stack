"""真实 SQL 状态转换、独立取消和 Turn 资源确认。"""

import asyncio
import importlib
import tempfile
import unittest
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.configs import config
from backend.database.models import AgentRun, AgentRunExecution, Conversation, Message, Project, ToolCall
from backend.database.repositories import AgentRunRepository
from backend.database.repositories.turn_repository import SandboxScope, TurnRepository
from backend.sandbox import service, worker
from backend.sandbox.providers.docker.client import DockerClient
from backend.sandbox.providers.docker.provider import DockerProvider
from backend.sandbox.transport import ExecutionRequest
from backend.service import agent_run_service
from backend.worker import lease
from test.test_agent_run_request_queue import _sqlite_async_adapter
from test.test_sandbox_docker import Engine


class TurnMigrationTest(unittest.TestCase):
    def test_backfill_is_tenant_scoped_and_reversible(self):
        migration = importlib.import_module("migrate.versions.0039_agent_turn")
        scripts = ScriptDirectory(str(Path(__file__).resolve().parents[1] / "migrate"))
        self.assertEqual(scripts.get_heads(), [migration.revision])
        self.assertEqual(migration.down_revision, "0038_model_provider_api_key_env")
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as db, patch.object(migration, "op", Operations(MigrationContext.configure(db))):
            db.exec_driver_sql("CREATE TABLE agent_run(id TEXT PRIMARY KEY, uid TEXT, run_type TEXT, created_by_run_id TEXT)")
            db.exec_driver_sql("INSERT INTO agent_run VALUES (?,?,?,?)", [
                ("a", "u", "chat", None), ("b", "u", "resume", "a"), ("c", "u", "resume", "b"),
                ("s", "u", "subagent", "c"), ("other", "x", "subagent", "a"), ("lost", "u", "resume", "missing"),
            ])
            migration.upgrade()
            self.assertEqual(dict(db.exec_driver_sql("SELECT id, turn_id FROM agent_run").all()),
                             {"a": "a", "b": "a", "c": "a", "s": "a", "other": "other", "lost": "lost"})
            migration.downgrade()
            self.assertEqual(len(db.exec_driver_sql("SELECT * FROM agent_run").first()), 4)


class TurnTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        tables = [m.__table__ for m in (Project, Conversation, Message, ToolCall, AgentRun, AgentRunExecution)]
        AgentRun.metadata.create_all(engine, tables=tables)
        self.db = Session(engine, expire_on_commit=False)
        self.addCleanup(self.db.close)
        self.db.add(Conversation(id=1, uid="u", thread_id="t", agent_id="agent", title="test"))
        self.db.commit()
        self.session = _sqlite_async_adapter(self.db)
        self.runs = AgentRunRepository(self.session)
        self.turns = TurnRepository(self.session)
        self.root = await self.start("root")
        self.scope = SandboxScope.for_run(self.root)

        @asynccontextmanager
        async def session():
            yield self.session

        self.enterContext(patch.object(service, "get_session_maker", return_value=session))
        self.notify = self.enterContext(patch.object(agent_run_service, "publish_agent_run_cancel_signal", new_callable=AsyncMock))

    async def start(self, rid, kind="chat", parent=None, uid="u"):
        run = await self.runs.create_run(
            run_id=rid, uid=uid, conversation_id=1, thread_id=rid if kind == "subagent" else "t",
            agent_slug="agent", request_id=f"req-{rid}", trigger_message_id=None, run_type=kind,
            created_by_run_id=parent, run_metadata={"turn_id": "untrusted"},
        )
        await self.runs.set_running(rid, worker_id=f"worker-{rid}")
        self.db.commit()
        return run

    async def finish(self, rid, status):
        result = await self.runs.set_agent_terminal(rid, status=status, worker_id=f"worker-{rid}")
        self.db.commit()
        return result.run.agent_status

    async def status(self):
        return await self.turns.status("root", "u")

    async def cancel(self):
        return await agent_run_service.cancel_turn(db=self.session, turn_id="root", uid="u")

    async def test_resume_inherits_turn_but_new_chat_does_not(self):
        self.assertEqual(self.scope, SandboxScope("root", "root", "u"))
        await self.turns.reserve(self.scope, "docker")
        await self.finish("root", "interrupted")
        self.assertFalse(await self.turns.releasable("docker", 600))
        first = await self.start("r1", "resume", "root")
        self.assertEqual(SandboxScope.for_run(first), self.scope)
        self.root.finished_at = datetime.now(UTC) - timedelta(hours=1)
        self.db.commit()
        self.assertFalse(await self.turns.releasable("docker", 600))
        await self.finish("r1", "interrupted")
        second = await self.start("r2", "resume", "r1")
        self.assertEqual(SandboxScope.for_run(second), self.scope)
        self.assertEqual((await self.cancel())["run_id"], "r2")
        self.notify.assert_awaited_once_with("r2")
        self.assertEqual(await self.turns.releasable("docker", 600), [self.scope])
        self.assertEqual(await self.finish("r2", "completed"), "cancelled")
        self.assertEqual((await self.status())["status"], "cancel_requested")
        await self.turns.released(self.scope, "docker")
        self.assertEqual((await self.status())["status"], "cancelled")
        self.assertEqual((await self.start("another")).turn_id, "another")

    async def test_idle_expiry_only_when_no_resume_exists(self):
        await self.turns.reserve(self.scope, "cube")
        await self.finish("root", "interrupted")
        self.root.finished_at = datetime.now(UTC) - timedelta(hours=1)
        self.db.commit()
        self.assertEqual(await self.turns.releasable("cube", 600), [self.scope])
        await self.start("next", "resume", "root")
        self.assertFalse(await self.turns.releasable("cube", 600))

    async def test_cancel_while_interrupted_reclaims_without_new_run(self):
        await self.turns.reserve(self.scope, "docker")
        await self.finish("root", "interrupted")
        self.assertEqual((await self.cancel())["status"], "cancel_requested")
        self.assertEqual(await self.turns.releasable("docker", 600), [self.scope])
        self.notify.assert_not_awaited()

    async def test_descendants_have_own_scopes_and_stop_even_if_redis_is_down(self):
        child = await self.start("child", "subagent", "root")
        grandchild = await self.start("grand", "subagent", "child")
        scopes = [self.scope, SandboxScope.for_run(child), SandboxScope.for_run(grandchild)]
        self.assertEqual({s.turn_id for s in scopes}, {"root"})
        self.assertEqual({s.owner_id for s in scopes}, {"root", "child", "grand"})
        for scope in scopes:
            await self.turns.reserve(scope, "docker")
        self.notify.side_effect = ConnectionError("unavailable")
        result = await self.cancel()
        self.assertEqual(result["status"], "cancel_requested")
        self.assertTrue(result["active_child"])
        self.assertEqual({r.agent_status for r in [self.root, child, grandchild]}, {"cancel_requested"})
        self.assertCountEqual(await self.turns.releasable("docker", 600), scopes)
        with self.assertRaises(ValueError):
            await self.start("too-late", "subagent", "child")
        await self.finish("root", "cancelled")
        for scope in scopes:
            await self.turns.released(scope, "docker")
        self.assertEqual((await self.status())["status"], "cancel_requested")
        await self.finish("grand", "cancelled")
        await self.finish("child", "cancelled")
        self.assertEqual((await self.cancel())["status"], "cancelled")

    async def test_cancel_reaches_grandchild_even_if_child_finished(self):
        await self.start("child", "subagent", "root")
        grandchild = await self.start("grand", "subagent", "child")
        scope = SandboxScope.for_run(grandchild)
        await self.turns.reserve(scope, "docker")
        await self.finish("child", "completed")
        await self.cancel()
        self.assertEqual(grandchild.agent_status, "cancel_requested")
        self.assertEqual(await self.turns.releasable("docker", 600), [scope])

    async def test_sql_fallback_reclaims_before_agent_finishes_without_queue_capacity(self):
        from unittest.mock import Mock

        provider = Mock(backend="docker", release_scope=AsyncMock(), inventory=AsyncMock(return_value=set()))
        await self.turns.reserve(self.scope, "docker")
        self.db.commit()
        ready = asyncio.Event()
        deleted = asyncio.Event()

        async def release(scope):
            self.assertEqual(scope, self.scope)
            self.assertEqual(self.root.agent_status, "cancel_requested")
            deleted.set()

        provider.release_scope.side_effect = release

        async def inventory():
            ready.set()
            await asyncio.Event().wait()  # 即使全量巡检阻塞，取消仍需独立生效。

        provider.inventory.side_effect = inventory
        with patch.object(worker, "CANCEL_POLL_SECONDS", 0.01):
            reaper = asyncio.create_task(worker._reap_sandboxes(provider))
            try:
                await asyncio.wait_for(ready.wait(), 1)
                self.notify.side_effect = ConnectionError("no Redis")
                await self.cancel()
                await asyncio.wait_for(deleted.wait(), 1)
                self.assertFalse((await self.status())["sandbox_pending"])
                self.assertEqual(self.root.agent_status, "cancel_requested")
            finally:
                reaper.cancel()
                await asyncio.gather(reaper, return_exceptions=True)
        self.assertEqual(await self.finish("root", "failed"), "cancelled")
        self.assertEqual((await self.status())["status"], "cancelled")

    async def test_failed_deletion_stays_pending_until_retry_succeeds(self):
        from unittest.mock import Mock

        provider = Mock(backend="docker", release_scope=AsyncMock(side_effect=[TimeoutError(), None]))
        await self.turns.reserve(self.scope, "docker")
        await self.cancel()
        await self.finish("root", "cancelled")
        with self.assertLogs(service.logger, level="ERROR"):
            await service.release_finished_sandboxes(provider, inventory=False)
        self.assertEqual((await self.status())["status"], "cancel_requested")
        await service.release_finished_sandboxes(provider, inventory=False)
        self.assertEqual((await self.status())["status"], "cancelled")
        self.assertEqual(provider.release_scope.await_count, 2)

    async def test_inflight_writer_stops_during_cancel_requested_and_keeps_partial_file(self):
        # 模拟 Engine 的流和进程，走实际 service.execute、SQL 登记和 Docker 删除请求。
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, "save_dir", str(root)))
        target = root / "workspaces/u/outputs/partial"
        engine = Engine()
        started, removed = asyncio.Event(), asyncio.Event()

        class Writer(httpx.AsyncByteStream):
            async def __aiter__(self):
                with target.open("ab", buffering=0) as output:
                    while not removed.is_set():
                        output.write(b"x")
                        started.set()
                        await asyncio.sleep(0.01)
                yield b""

        async def handle(request):
            response = await engine.handle(request)
            if request.method == "DELETE":
                removed.set()
            if "/exec/" in request.url.path and request.url.path.endswith("/start"):
                return httpx.Response(200, stream=Writer())
            return response

        provider = DockerProvider(client=DockerClient("/test.sock", transport=httpx.MockTransport(handle)))
        self.addAsyncCleanup(provider.shutdown_async)
        command = ExecutionRequest(
            command_id="a" * 32, run_id="root", owner="worker-root", uid="u", thread_id="t",
            command="write", timeout=10, skill_dir=".",
        )
        locks = {}
        job = asyncio.create_task(service.execute(command, provider=provider, locks=locks, claim=AsyncMock()))
        try:
            async with asyncio.timeout(3):
                await started.wait()
                self.assertTrue((await self.status())["sandbox_pending"])
                await self.cancel()
                await service.release_finished_sandboxes(provider, inventory=False)
                await job
                self.assertTrue(removed.is_set())
                self.assertFalse(locks["u"].locked())
                self.assertEqual(self.root.agent_status, "cancel_requested")
                self.assertFalse((await self.status())["sandbox_pending"])
                self.assertEqual(await provider.run_containers(), {})
                self.assertTrue(target.read_bytes())
                with self.assertRaises(PermissionError):
                    await service.execute(command, provider=provider, locks=locks, claim=AsyncMock())
        finally:
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)

    async def test_http_turn_status_verifies_ownership_and_reports_cleanup(self):
        from fastapi import FastAPI

        from backend.api.router.agent_router import agent_router
        from backend.database import get_db
        from backend.utils.auth import get_current_user

        user = SimpleNamespace(uid="other")

        async def identity():
            return user

        async def database():
            return self.session

        app = FastAPI()
        app.include_router(agent_router, prefix="/api")
        app.dependency_overrides.update({get_current_user: identity, get_db: database})
        path = "/api/agent/turns/root"
        await self.turns.reserve(self.scope, "docker")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
            self.assertEqual((await http.get(path)).status_code, 404)
            self.assertEqual((await http.post(path + "/cancel")).status_code, 404)
            self.assertEqual(self.root.agent_status, "running")
            user.uid = "u"
            response = await http.post(path + "/cancel")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {
                "turn_id": "root", "run_id": "root", "status": "cancel_requested",
                "sandbox_pending": True, "active_child": False,
            })
            await self.finish("root", "cancelled")
            self.assertEqual((await http.get(path)).json()["status"], "cancel_requested")
            await self.turns.released(self.scope, "docker")
            self.assertEqual((await http.get(path)).json()["status"], "cancelled")

    async def test_user_and_owner_isolation(self):
        with self.assertRaises(LookupError):
            await agent_run_service.cancel_turn(db=self.session, turn_id="root", uid="other")
        with self.assertRaises(ValueError):
            await self.start("forged", "subagent", "root", uid="other")
        with self.assertRaises(PermissionError):
            await self.turns.reserve(SandboxScope("fake", "root", "u"), "docker")
        self.assertEqual(self.root.agent_status, "running")

    async def test_agent_sql_fallback_handles_redis_failure_and_ignores_stale_wakeup(self):
        for hint in (True, ConnectionError("lost")):
            stop = SimpleNamespace(stopped=False, reason=None)
            check = AsyncMock(return_value=stop)
            signal = AsyncMock(return_value=True)
            if isinstance(hint, Exception):
                signal.side_effect = hint
            with (
                patch.object(lease, "CANCEL_POLL_SECONDS", 0.01),
                patch.object(lease, "wait_agent_run_cancel_signal", signal),
                patch.object(lease, "_check_run_stopped", check),
            ):
                controller = lease.AgentRunController("root", "worker-root")
                controller.start()
                try:
                    async with asyncio.timeout(1):
                        while not check.await_count:
                            await asyncio.sleep(0.01)
                        self.assertFalse(await controller.has_cancel_signal())
                        stop.stopped, stop.reason = True, "cancel_requested"
                        await controller.wait_cancel_signal()
                finally:
                    await controller.close()
