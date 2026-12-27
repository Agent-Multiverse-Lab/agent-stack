"""以 Docker Engine HTTP 接口验证 Run 容器的创建、执行和回收。"""

import asyncio
import json
import multiprocessing
import os
import runpy
import struct
import tempfile
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from arq.jobs import Job
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from backend.api.dependencies.auth import get_current_user
from backend.api.router.workspace.sandbox import router as sandbox_router
from backend.configs import config
from backend.infrastructure.database import User, get_db
from backend.infrastructure.database.models import AgentRun, AgentRunExecution, AgentSession, AgentSessionRelation, AgentTurn, Message, Project, ToolCall
from backend.sandbox import client, docker_runtime, service, transport, worker
from backend.sandbox.providers.docker.client import DockerClient, _read_logs
from backend.sandbox.providers.docker.provider import OWNER_LABEL, RUN_LABEL, SCOPE_LABEL, DockerCapacityError, DockerProvider, execution_label
from backend.sandbox.providers.factory import create_provider
from backend.sandbox.transport import MAX_OUTPUT_BYTES, ExecutionRequest
from backend.services.agent_service.execution import runtime_cleanup
from backend.services.agent_service.models.docker_sandbox import DockerCommand, DockerSandbox
from backend.services.agent_service.models.sandbox_settings import SandboxSettings
from backend.services.agent_service.repositories import AgentRunRepository
from backend.services.agent_service.repositories.sandbox_settings import effective_limits
from test.support.schema import create_test_tables


def finish_run_and_crash(url, schema, run_id, owner):
    """子进程提交真实事务，刚进入投递函数便退出。"""
    from backend.worker import lease

    async def crash_before_enqueue(_run_id):
        os._exit(73)

    async def finish():
        engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        with patch.object(config, "sandbox_provider", "docker"), patch.object(
            lease.postgres_manager, "get_async_session_context", sessions.begin
        ), patch.object(
            lease, "enqueue_sandbox_release", crash_before_enqueue
        ):
            await lease.set_run_terminal(run_id, status="completed", worker_id=owner)

    asyncio.run(finish())


def frame(data, stream=1):
    return struct.pack(">B3xI", stream, len(data)) + data


class Engine:
    def __init__(self):
        self.containers = {}
        self.commands = {}
        self.next_id = 1
        self.calls = []
        self.logs = frame(b"out\n") + frame(b"err", 2)

    def new_id(self):
        result = f"{self.next_id:064x}"
        self.next_id += 1
        return result

    def create(self, name, spec):
        cid = self.new_id()
        self.containers[cid] = {
            "Id": cid, "Name": f"/{name}", "Config": spec, "State": {"Status": "created"},
            "Mounts": [
                {"Destination": m["Target"], "Source": m["Source"], "RW": not m["ReadOnly"], "Type": m["Type"]}
                for m in spec["HostConfig"]["Mounts"]
            ],
        }
        return cid

    async def handle(self, request):
        path = request.url.path.removeprefix("/v1.45/").split("/")
        self.calls.append((request.method, "/".join(path)))
        if path == ["containers", "create"]:
            name = request.url.params["name"]
            if any(c["Name"] == f"/{name}" for c in self.containers.values()):
                return httpx.Response(409)
            return httpx.Response(201, json={"Id": self.create(name, json.loads(request.content))})
        if path == ["containers", "json"]:
            assert request.url.params["all"] == "1"
            filters = json.loads(request.url.params["filters"])["label"]
            summaries = []
            for c in self.containers.values():
                labels = c["Config"]["Labels"]
                values = set(labels) | {f"{k}={v}" for k, v in labels.items()}
                if set(filters) <= values:
                    summaries.append({"Id": c["Id"], "Names": [c["Name"]], "Labels": labels})
            return httpx.Response(200, json=summaries)
        if path[0] == "exec":
            cmd = self.commands[path[1]]
            if path[2] == "start":
                assert json.loads(request.content) == {"Detach": False, "Tty": False}
                cmd["started"] = True
                acknowledgement = frame(cmd["spec"]["Cmd"][4].encode())
                return httpx.Response(200, content=acknowledgement + self.logs)
            assert path[2] == "json" and cmd["started"]
            return httpx.Response(200, json={"Running": False, "ExitCode": 7})
        assert path[0] == "containers"
        c = next((c for c in self.containers.values() if path[1] in {c["Id"], c["Name"][1:]}), None)
        if c is None:
            return httpx.Response(404)
        if request.method == "DELETE":
            assert request.url.params["force"] == "1"
            del self.containers[c["Id"]]
            return httpx.Response(204)
        if path[2] == "json":
            return httpx.Response(200, json=c)
        if path[2] == "start":
            c["State"]["Status"] = "running"
            return httpx.Response(204)
        assert path[2] == "exec" and c["State"]["Status"] == "running"
        eid = self.new_id()
        self.commands[eid] = {"container": c["Id"], "spec": json.loads(request.content), "started": False}
        return httpx.Response(201, json={"Id": eid})


class DockerSandboxTest(IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for key, value in {
            "save_dir": str(self.root), "sandbox_provider": "docker",
            "sandbox_docker_host_save_dir": "/host/shared", "sandbox_docker_image": "python:3.13-slim",
            "sandbox_execute_timeout_seconds": 12, "cube_template_id": "",
        }.items():
            self.enterContext(patch.object(config, key, value))
        self.engine = Engine()
        self.client = DockerClient("/test.sock", transport=httpx.MockTransport(self.engine.handle))
        self.provider = DockerProvider(client=self.client)
        self.addAsyncCleanup(self.provider.shutdown_async)
        self.req = ExecutionRequest(command_id="a" * 32, run_id="r1", owner="worker", uid="alice", thread_id="t1",
                                    skill_dir="tool", command="echo '$USER'", timeout=99)
        self.authorize_from_db = service._authorized
        self.guard_from_db = service._guard_start
        self.settings_from_db = service._session_settings
        self.enterContext(patch.object(service, "_session_settings", AsyncMock(return_value=(None, effective_limits(None)))))
        self.enterContext(patch.object(service, "docker_runtime", SimpleNamespace(
            reserve=AsyncMock(), finish=AsyncMock(), lock_entry=AsyncMock(return_value=None),
        )))
        self.enterContext(patch.object(service, "_guard_start", side_effect=lambda _, **kw: nullcontext()))
        self.auth = self.enterContext(patch.object(service, "_authorized", AsyncMock(return_value=True)))
        self.claim = AsyncMock()
        self.locks = {}

    async def execute(self):
        return await service.execute(self.req, provider=self.provider, locks=self.locks, claim=self.claim)

    def use_real_engine(self, *run_ids):
        self.enterContext(patch.object(config, "sandbox_docker_host_save_dir", str(self.root)))
        self.enterContext(patch.object(config, "sandbox_docker_socket", os.getenv("SANDBOX_DOCKER_SOCKET", "/var/run/docker.sock")))
        self.provider = DockerProvider()
        self.addAsyncCleanup(self.provider.shutdown_async)

        async def cleanup():
            for rid in run_ids:
                for cid in (await self.provider.run_containers(rid)).values():
                    await self.provider.client.remove(cid)
        self.addAsyncCleanup(cleanup)

    async def test_personal_timeout_controls_docker_and_cleanup_deadline(self):
        limits = effective_limits(SandboxSettings(uid=self.req.uid, execute_seconds=4))
        with patch.object(service, "_session_settings", AsyncMock(return_value=(None, limits))):
            await self.execute()
        command, = self.engine.commands.values()
        self.assertIn("4s", command["spec"]["Cmd"])
        self.assertEqual(service.docker_runtime.reserve.await_args.args[-1], 4)

    async def test_two_execs_one_container_next_run_new_container(self):
        first = await self.execute()
        self.req.command_id = "b" * 32
        self.req.command = "pwd"
        await self.execute()
        self.req.run_id = "r2"
        await self.execute()
        c1, c2 = self.engine.containers
        self.assertEqual([c["container"] for c in self.engine.commands.values()], [c1, c1, c2])
        calls = [c["spec"] for c in self.engine.commands.values()]
        self.assertEqual([x["Cmd"][-1] for x in calls], ["echo '$USER'", "pwd", "pwd"])
        self.assertIn("12s", calls[0]["Cmd"])
        self.assertEqual(self.auth.await_count, 6)
        self.assertEqual(self.claim.await_count, 3)
        self.assertEqual(first, dict(command_id="a" * 32, output="out\nerr", exit_code=7, truncated=False))
        c = self.engine.containers[c1]
        self.assertEqual(c["Name"], "/agent-stack-run-r1")
        self.assertEqual(c["Config"]["Labels"], {
            SCOPE_LABEL: "run", RUN_LABEL: "r1", OWNER_LABEL: execution_label(self.req.owner),
        })
        self.assertEqual(c["Config"]["WorkingDir"], "/workspace")
        host = c["Config"]["HostConfig"]
        self.assertEqual(host["NetworkMode"], "none")
        self.assertTrue(host["ReadonlyRootfs"])
        self.assertEqual(host["CapDrop"], ["ALL"])
        self.assertEqual([(m["Source"], m["Target"], m["ReadOnly"]) for m in host["Mounts"]],
                         [("/host/shared/workspaces/alice", "/workspace", False), ("/host/shared/skills/tool", "/skill", True)])
        self.assertNotIn("docker.sock", str(host))
        self.assertTrue((self.root / "workspaces/alice/outputs").is_dir())

    async def test_revocation_and_failed_claim_never_start_user_command(self):
        self.auth.side_effect = [False, True, False, True, True]
        with self.assertRaises(PermissionError):
            await self.execute()
        self.assertFalse(self.engine.calls)
        with self.assertRaises(PermissionError):
            await self.execute()
        self.claim.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            await self.execute()
        (c,) = self.engine.containers.values()
        self.assertEqual(c["State"]["Status"], "created")
        self.assertFalse(self.engine.commands)

    async def test_cancelled_creator_is_rediscovered(self):
        created = asyncio.Event()
        create = self.client.create

        async def lose_reply(*args):
            await create(*args)
            created.set()
            await asyncio.Event().wait()

        with patch.object(self.client, "create", side_effect=lose_reply):
            task = asyncio.create_task(self.execute())
            await asyncio.wait_for(created.wait(), timeout=2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        cid, = self.engine.containers
        await self.execute()
        self.assertEqual(await self.provider.run_containers(), {"r1": cid})

    async def test_racing_first_creation_rediscovers_winner(self):
        inspect = self.client.inspect
        barrier = asyncio.Barrier(2)

        async def simultaneous_lookup(name):
            result = await inspect(name)
            if result is None:
                await barrier.wait()
            return result

        with patch.object(self.client, "inspect", side_effect=simultaneous_lookup):
            # 模拟两个服务消费者各自持有独立的进程内锁。
            await asyncio.gather(self.execute(), service.execute(self.req, provider=self.provider, locks={}, claim=self.claim))
        self.assertEqual(len(self.engine.containers), 1)
        self.assertEqual(len(self.engine.commands), 2)

    async def test_refuses_foreign_container_changed_mounts_and_stopped_container(self):
        await self.execute()
        c, = self.engine.containers.values()
        for obj, change in [(c["Config"]["Labels"], {RUN_LABEL: "other"}), (c["Mounts"][1], {"RW": True}),
                            (c["State"], {"Status": "exited"})]:
            with self.subTest(change=change), patch.dict(obj, change), self.assertRaises(RuntimeError):
                await self.execute()
        self.assertEqual(len(self.engine.commands), 1)
        self.assertEqual(len(self.engine.containers), 1)

    async def test_retry_cannot_inherit_previous_execution_or_delete_replacement(self):
        await self.execute()
        cid, = self.engine.containers
        with patch.object(self.req, "owner", "different"), self.assertRaisesRegex(RuntimeError, "execution"):
            await self.execute()
        with self.assertRaisesRegex(RuntimeError, "identity"):
            await self.provider.release("r1", container_id=cid, owner="different")
        with self.assertRaisesRegex(RuntimeError, "replacement"):
            await self.provider.release("r1", container_id="f" * 64, owner=self.req.owner)
        self.assertIn(cid, self.engine.containers)

    async def test_failed_stream_never_replays_or_deletes_shared_container(self):
        self.engine.logs = frame(b"broken")[:-1]
        with self.assertRaises(ValueError):
            await self.execute()
        self.assertEqual(len(self.engine.commands), 1)
        self.assertEqual(len(self.engine.containers), 1)

    async def test_supervisor_failure_cannot_return_a_command_slot_as_confirmed(self):
        post = self.engine.handle

        async def crash(request):
            response = await post(request)
            if "/exec/" in request.url.path and request.url.path.endswith("/start"):
                return httpx.Response(200, content=frame(b"supervisor died", 2))
            return response

        client = DockerClient("/test.sock", transport=httpx.MockTransport(crash))
        self.addAsyncCleanup(client.close)
        with patch.object(self.provider, "client", client), self.assertRaisesRegex(RuntimeError, "acknowledgement"):
            await self.execute()
        cid, = self.engine.containers
        service.docker_runtime.finish.assert_awaited_once_with(self.req, cid, confirmed=False)

    async def test_logs_split_across_frames_and_utf8_budget(self):
        async def chunks():
            for byte in frame("文".encode()) + frame(b"!", 2):
                yield bytes([byte])
        self.assertEqual(await _read_logs(chunks()), ("文!", False))
        self.engine.logs = frame("文".encode() * (MAX_OUTPUT_BYTES // 3 + 1)) + frame(b"discard")
        result = await self.execute()
        self.assertTrue(result["truncated"])
        self.assertEqual(result["output"], "文" * (MAX_OUTPUT_BYTES // 3))

    async def test_invalid_paths_rejected_before_daemon(self):
        for field, value in (("uid", "a/b"), ("run_id", "../other"), ("skill_dir", "../other")):
            with patch.object(self.req, field, value), self.assertRaises(ValueError):
                await self.execute()
        self.provider.host_dir = "relative"
        with self.assertRaises(ValueError):
            await self.execute()
        self.assertFalse(self.engine.calls)

    async def test_reaper_checks_terminal_state_and_handles_duplicate_and_late_messages(self):
        await self.execute()
        self.req.run_id = "r2"
        await self.execute()
        c1, c2 = self.engine.containers
        self.enterContext(patch.object(service, "get_session_maker"))
        repo = self.enterContext(patch.object(service, "AgentRunRepository")).return_value
        ended = SimpleNamespace(runtime_cleanup_pending=True)
        repo.runtime_cleanup_ids = AsyncMock(return_value=["r1"])
        repo.lock_runtime_cleanup = AsyncMock(side_effect=lambda rid: ended if rid == "r1" else None)
        ctx = {"job_id": "sandbox-release:r2", "provider": self.provider}
        await worker.release_sandbox(ctx, "r2")
        self.assertEqual(set(self.engine.containers), {c1, c2})
        # r1 的回收通知丢失。巡检仅使用 Docker 标签和数据库终态。
        await service.release_finished_sandboxes(self.provider)
        repo.runtime_cleanup_ids.assert_awaited_with(["r1", "r2"])
        self.assertFalse(ended.runtime_cleanup_pending)
        self.assertEqual(set(self.engine.containers), {c2})
        ctx["job_id"] = "sandbox-release:r1"
        await worker.release_sandbox(ctx, "r1")
        repo.lock_runtime_cleanup.assert_awaited_with("r1")
        self.assertEqual(set(self.engine.containers), {c2})
        self.req.run_id = "r1"
        self.auth.return_value = False
        with self.assertRaises(PermissionError):
            await self.execute()
        self.assertEqual(set(self.engine.containers), {c2})

    async def test_worker_starts_and_stops_its_own_sweep(self):
        called = asyncio.Event()
        async def sweep(provider):
            self.assertIsInstance(provider, DockerProvider)
            called.set()
        ctx = {}
        self.enterContext(patch.object(service, "cancel_pending_commands", AsyncMock()))
        self.enterContext(patch.object(docker_runtime, "due_ids", AsyncMock(return_value=[])))
        with patch.object(config, "sandbox_service_secret", SecretStr("s" * 32)), patch.object(config, "database_url", "postgres://test"), patch.object(service, "release_finished_sandboxes", sweep):
            await worker.startup(ctx)
            await asyncio.wait_for(called.wait(), timeout=2)
            reaper = ctx["reaper"]
            canceller = ctx["canceller"]
            command_reaper = ctx["command_reaper"]
            await worker.shutdown(ctx)
            self.assertTrue(reaper.cancelled())
            self.assertTrue(command_reaper.cancelled())
            self.assertTrue(canceller.cancelled())
        with patch.object(config, "sandbox_provider", "cube"), self.assertRaisesRegex(RuntimeError, "CUBE_TEMPLATE_ID"):
            create_provider()
        with patch.object(config, "sandbox_provider", "unknown"), self.assertRaises(ValueError):
            create_provider()
        with patch.object(worker, "build_worker") as build, patch("logging.config.dictConfig") as configure:
            runpy.run_module("backend.sandbox.main", run_name="__main__")
            configure.assert_called_once()
            build.return_value.run.assert_called_once()

    async def test_sweep_retries_failed_removal_and_preserves_foreign_container(self):
        await self.execute()
        cid, = self.engine.containers
        foreign = self.engine.create("different-app", self.engine.containers[cid]["Config"])
        self.enterContext(patch.object(service, "get_session_maker"))
        repo = self.enterContext(patch.object(service, "AgentRunRepository")).return_value
        ended = SimpleNamespace(runtime_cleanup_pending=True)
        repo.runtime_cleanup_ids = AsyncMock(return_value=["r1"])
        repo.lock_runtime_cleanup = AsyncMock(return_value=ended)
        with patch.object(self.client, "remove", side_effect=httpx.ConnectError("unavailable")), self.assertLogs(
            service.logger, level="ERROR"
        ):
            await service.release_finished_sandboxes(self.provider)
        self.assertEqual(set(self.engine.containers), {cid, foreign})
        self.assertTrue(ended.runtime_cleanup_pending)
        # 即使删除接口返回成功，也要确认容器确实消失。
        with patch.object(self.client, "remove", AsyncMock()), self.assertLogs(service.logger, level="ERROR"):
            await service.release_finished_sandboxes(self.provider)
        self.assertTrue(ended.runtime_cleanup_pending)
        await service.release_finished_sandboxes(self.provider)
        self.assertEqual(set(self.engine.containers), {foreign})
        self.assertFalse(ended.runtime_cleanup_pending)

    async def postgres_run(self):
        url = os.environ["SANDBOX_TEST_POSTGRES_URL"]
        schema = f"sandbox_{uuid4().hex}"
        admin = create_async_engine(url)
        self.addAsyncCleanup(admin.dispose)
        async with admin.begin() as db:
            await db.execute(CreateSchema(schema))

        async def drop_schema():
            async with admin.begin() as db:
                await db.execute(DropSchema(schema, cascade=True))
        self.addAsyncCleanup(drop_schema)

        db_engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
        self.addAsyncCleanup(db_engine.dispose)
        sessions = async_sessionmaker(db_engine, expire_on_commit=False)
        async with db_engine.begin() as conn:
            await conn.run_sync(create_test_tables, User, SandboxSettings, Project, AgentSession, AgentSessionRelation, AgentTurn, Message, ToolCall, AgentRun, AgentRunExecution, DockerSandbox, DockerCommand)
        rid = self.req.run_id = uuid4().hex
        async with sessions.begin() as db:
            db.add(AgentSession(id=1, uid=self.req.uid, thread_id=self.req.thread_id, agent_id="test", title="test"))
            await db.flush()
            db.add(AgentRun(id=rid, agent_session_id=1, uid=self.req.uid, thread_id=self.req.thread_id, agent_id="test"))
            await db.flush()
            await AgentRunRepository(db).set_running(rid, worker_id=self.req.owner)
        self.enterContext(patch.object(service, "docker_runtime", docker_runtime))
        self.enterContext(patch.object(docker_runtime, "get_session_maker", return_value=sessions))
        self.enterContext(patch.object(service, "get_session_maker", return_value=sessions))
        self.enterContext(patch.object(service, "_authorized", self.authorize_from_db))
        self.enterContext(patch.object(service, "_guard_start", self.guard_from_db))
        self.enterContext(patch.object(service, "_session_settings", self.settings_from_db))
        return sessions, url, schema, rid

    async def sandbox_api(self, sessions):
        user = SimpleNamespace(uid=self.req.uid)
        app = FastAPI()
        app.include_router(sandbox_router)

        async def database():
            async with sessions.begin() as db:
                yield db

        app.dependency_overrides[get_current_user] = lambda: user
        app.dependency_overrides[get_db] = database
        api = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ))
        return app, user, api

    @skipUnless(os.getenv("SANDBOX_TEST_POSTGRES_URL"), "requires a test PostgreSQL database")
    async def test_docker_api_scopes_status_and_rebuild_to_owned_idle_generation(self):
        sessions, _, _, rid = await self.postgres_run()
        await self.execute()
        app, user, api = await self.sandbox_api(sessions)
        path = "/sandbox/runtime"
        item, = (await api.get(path)).json()
        self.assertEqual((item["run_id"], item["status"]), (rid, "idle"))
        self.assertEqual(set(item), {"run_id", "thread_id", "status", "command_id", "deadline", "generation", "commands"})
        rebuild = f"{path}/{item['generation']}/rebuild"
        user.uid = "different-user"
        self.assertEqual((await api.get(path)).json(), [])
        self.assertEqual((await api.post(rebuild)).status_code, 404)
        user.uid = self.req.uid
        with patch.object(config, "sandbox_provider", "cube"):
            self.assertEqual((await api.get(path)).status_code, 404)
            self.assertEqual((await api.post(rebuild)).status_code, 404)
        cid, = self.engine.containers
        await self.reserve(sessions, self.req, cid, 5)
        self.assertEqual((await api.post(rebuild)).status_code, 409)
        item, = (await api.get(path)).json()
        self.assertEqual(item["status"], "running")
        self.assertEqual(item["commands"], [dict(command_id=self.req.command_id, deadline=item["deadline"], cancel_requested=False)])
        cancel = f"{path}/{item['generation']}/commands/{self.req.command_id}/cancel"
        user.uid = "different-user"
        self.assertEqual((await api.post(cancel)).status_code, 404)
        user.uid = self.req.uid
        self.assertEqual((await api.post(cancel.replace(item["generation"], uuid4().hex))).status_code, 404)
        self.assertEqual((await api.post(cancel.replace(self.req.command_id, uuid4().hex))).status_code, 404)
        with patch.object(config, "sandbox_provider", "cube"):
            self.assertEqual((await api.post(cancel)).status_code, 404)
        for _ in range(2):
            response = await api.post(cancel)
            self.assertEqual(response.status_code, 202)
            self.assertEqual(response.json(), {"status": "cancelling"})
        self.assertEqual((await api.post(rebuild)).status_code, 409)
        self.assertTrue((await api.get(path)).json()[0]["commands"][0]["cancel_requested"])
        await docker_runtime.finish(self.req, cid, confirmed=True)
        self.assertEqual((await api.post(cancel)).status_code, 404)
        # 旧容器已被外部删除。必须先确认旧登记可回收，不能静默替换。
        await self.client.remove(cid)
        with self.assertRaisesRegex(RuntimeError, "changed"):
            await self.execute()
        self.assertFalse(self.engine.containers)
        for _ in range(2):
            self.assertEqual((await api.post(rebuild)).status_code, 202)
        self.assertEqual((await api.get(path)).json()[0]["status"], "releasing")
        await service.release_candidates(self.provider, await docker_runtime.due_ids())
        self.assertEqual((await api.get(path)).json(), [])
        await self.execute()
        self.assertEqual((await api.post(rebuild)).status_code, 404)
        self.assertNotEqual((await api.get(path)).json()[0]["generation"], item["generation"])
        app.dependency_overrides.pop(get_current_user)
        self.assertEqual((await api.get(path)).status_code, 401)

    @skipUnless(os.getenv("SANDBOX_TEST_POSTGRES_URL"), "requires a test PostgreSQL database")
    async def test_lost_service_deadline_and_expired_worker_reap_without_terminal_notification(self):
        sessions, _, _, rid = await self.postgres_run()
        await self.execute()
        old, = self.engine.containers
        await self.reserve(sessions, self.req, old, 5)
        self.assertEqual(await docker_runtime.due_ids(), [])
        past = datetime.now(UTC) - timedelta(seconds=1)
        async with sessions.begin() as db:
            command = await db.get(DockerCommand, self.req.command_id)
            command.deadline = past
        self.assertEqual(await docker_runtime.due_ids(), [])
        with patch("backend.sandbox.providers.docker.commands.stop_command", AsyncMock()) as stop:
            await service.cancel_pending_commands(self.provider)
            stop.assert_awaited_once_with(self.client, old, self.req.command_id)
        self.assertIn(old, self.engine.containers)
        async with sessions.begin() as db:
            self.assertIsNone(await db.get(DockerCommand, self.req.command_id))
            row = await db.get(DockerSandbox, rid)
            row.cleanup_requested = True
        await service.release_candidates(self.provider, await docker_runtime.due_ids())
        self.assertNotIn(old, self.engine.containers)
        await self.execute()
        current, = self.engine.containers
        await self.reserve(sessions, self.req, current, 5)
        await docker_runtime.finish(self.req, old, confirmed=True)
        async with sessions.begin() as db:
            self.assertEqual((await db.get(DockerCommand, self.req.command_id)).run_id, rid)
            lease = await AgentRunRepository(db).agent_run_execution_repo.get_active_execution(rid)
            lease.lease_expires_at = past
        await service.release_candidates(self.provider, await docker_runtime.due_ids())
        self.assertEqual(self.engine.containers, {})

    @skipUnless(os.getenv("SANDBOX_TEST_POSTGRES_URL"), "requires a test PostgreSQL database")
    async def test_single_command_cancel_after_claim_prevents_exec_start(self):
        sessions, _, _, rid = await self.postgres_run()
        original = self.client.http.post

        async def cancel_before_start(path, **kwargs):
            response = await original(path, **kwargs)
            if path.endswith("/exec"):
                await docker_runtime.cancel_request(self.req.model_copy(update={"owner": "stale"}))
                self.assertEqual(await docker_runtime.pending_stops(), [])
                await docker_runtime.cancel_request(self.req)
            return response

        with patch.object(self.client.http, "post", side_effect=cancel_before_start), self.assertRaises(PermissionError):
            await self.execute()
        self.claim.assert_awaited_once()
        self.assertEqual([cmd["started"] for cmd in self.engine.commands.values()], [False])
        target, = await docker_runtime.pending_stops()
        self.assertEqual((target.run_id, target.command_id), (rid, self.req.command_id))
        await self.client.remove(target.container_id)
        await service.cancel_pending_commands(self.provider)
        self.assertEqual(await docker_runtime.due_ids(), [rid])
        await service.release_candidates(self.provider, [rid])
        async with sessions() as db:
            self.assertIsNone(await db.get(DockerCommand, self.req.command_id))

    async def reserve(self, sessions, request, cid, timeout):
        async with sessions.begin() as db:
            await docker_runtime.reserve(db, request, cid, timeout)

    @skipUnless(os.getenv("SANDBOX_TEST_POSTGRES_URL"), "requires a test PostgreSQL database")
    async def test_idle_rebuild_cannot_interleave_with_command_registration(self):
        sessions, _, _, rid = await self.postgres_run()
        await self.execute()
        original = docker_runtime.reserve

        async def observe_reservation(db, request, cid, timeout):
            async with sessions.begin() as other:
                query = select(DockerSandbox).where(DockerSandbox.run_id == rid).with_for_update(skip_locked=True)
                self.assertIsNone(await other.scalar(query))
            await original(db, request, cid, timeout)

        async def observe_claim():
            async with sessions() as db:
                self.assertIsNotNone(await db.get(DockerCommand, self.req.command_id))

        self.claim.side_effect = observe_claim
        with patch.object(docker_runtime, "reserve", observe_reservation):
            await self.execute()

    @skipUnless(os.getenv("SANDBOX_TEST_POSTGRES_URL"), "requires a test PostgreSQL database")
    async def test_concurrent_reservations_share_limit_and_reject_stale_stops(self):
        sessions, _, _, rid = await self.postgres_run()
        await self.execute()
        cid, = self.engine.containers
        requests = [self.req.model_copy(update={"command_id": uuid4().hex}) for _ in range(3)]
        with patch.object(config, "sandbox_container_max_execs", 2):
            results = await asyncio.gather(*(self.reserve(sessions, req, cid, 5) for req in requests), return_exceptions=True)
        self.assertEqual(results.count(None), 2)
        self.assertEqual(sum(isinstance(item, DockerCapacityError) for item in results), 1)
        first, second = [req for req, result in zip(requests, results, strict=True) if result is None]
        await docker_runtime.cancel_request(first)
        stale, = await docker_runtime.pending_stops()
        await docker_runtime.finish(first, cid, confirmed=True)
        await docker_runtime.confirm_stop(stale, container_gone=True)
        async with sessions() as db:
            self.assertFalse((await db.get(DockerSandbox, rid)).cleanup_requested)
            self.assertFalse((await db.get(DockerCommand, second.command_id)).cancel_requested)

    @skipUnless(os.getenv("RUN_DOCKER_SANDBOX_TEST") == "1" and os.getenv("SANDBOX_TEST_POSTGRES_URL"), "requires Docker and PostgreSQL")
    async def test_real_parallel_commands_cancel_one_via_api_and_reuse_container(self):
        sessions, _, _, rid = await self.postgres_run()
        self.use_real_engine(rid)
        _, _, api = await self.sandbox_api(sessions)
        output = self.root / "workspaces/alice/outputs"
        self.enterContext(patch.object(config, "sandbox_container_max_execs", 2))
        self.req.command = "touch outputs/first && sleep 10 && touch outputs/late"
        peer = self.req.model_copy(update={
            "command_id": uuid4().hex,
            "command": "touch outputs/second && while [ ! -e outputs/done ]; do sleep 0.05; done; printf kept",
        })
        first = asyncio.create_task(self.execute())
        second = asyncio.create_task(service.execute(peer, provider=self.provider, locks=self.locks, claim=self.claim))
        try:
            async with asyncio.timeout(8):
                while not all((output / name).exists() for name in ("first", "second")):
                    for task in (first, second):
                        if task.done():
                            self.fail(str(task.result()))
                    await asyncio.sleep(0.05)
                path = "/sandbox/runtime"
                cid = (await self.provider.run_containers(rid))[rid]
                instance, = (await api.get(path)).json()
                self.assertEqual({cmd["command_id"] for cmd in instance["commands"]}, {peer.command_id, self.req.command_id})
                third = peer.model_copy(update={"command_id": uuid4().hex, "command": "printf again"})
                with self.assertRaises(DockerCapacityError):
                    await service.execute(third, provider=self.provider, locks=self.locks, claim=self.claim)
                self.assertEqual(self.claim.await_count, 2)
                cancel = f"{path}/{instance['generation']}/commands/{self.req.command_id}/cancel"
                self.assertEqual((await api.post(cancel)).status_code, 202)
                await service.cancel_pending_commands(self.provider)
                self.assertEqual((await first)["exit_code"], 143)
                self.assertFalse(second.done())
                remaining = (await api.get(path)).json()[0]["commands"]
                self.assertEqual([cmd["command_id"] for cmd in remaining], [peer.command_id])
                result = await service.execute(third, provider=self.provider, locks=self.locks, claim=self.claim)
                self.assertEqual(result["output"], "again")
                (output / "done").touch()
                self.assertEqual((await second)["output"], "kept")
                self.assertEqual((await self.provider.run_containers(rid))[rid], cid)
                self.assertFalse((output / "late").exists())
                self.assertEqual((await api.get(path)).json()[0]["status"], "idle")
        finally:
            first.cancel()
            second.cancel()
            await asyncio.gather(first, second, return_exceptions=True)

    @skipUnless(os.getenv("RUN_DOCKER_SANDBOX_TEST") == "1" and os.getenv("SANDBOX_TEST_POSTGRES_URL"), "requires Docker and PostgreSQL")
    async def test_real_project_mount_shared_by_peers_but_not_other_projects(self):
        sessions, _, _, rid = await self.postgres_run()
        peer, other = uuid4().hex, uuid4().hex
        self.use_real_engine(rid, peer, other)
        home = self.root / "workspaces/alice"
        for name in ("one", "two"):
            directory = home / "projects" / name
            directory.mkdir(parents=True)
            (directory / "input.txt").write_text(name)
        async with sessions.begin() as db:
            for name in ("one", "two"):
                db.add(Project(project_id=name, name=name, uid="alice", workdir_path=f"projects/{name}"))
            await db.flush()
            parent = await db.get(AgentSession, 1)
            parent.project_id, parent.workdir_path = "one", "projects/one"
            for index, run_id, name in ((2, peer, "one"), (3, other, "two")):
                thread = f"t{index}"
                db.add(AgentSession(id=index, uid="alice", thread_id=thread, agent_id="test", title=name,
                                    project_id=name, workdir_path=f"projects/{name}"))
                await db.flush()
                db.add(AgentRun(id=run_id, agent_session_id=index, uid="alice", thread_id=thread, agent_id="test"))
                await db.flush()
                await AgentRunRepository(db).set_running(run_id, worker_id=self.req.owner)
        self.req.command = "test $(cat input.txt) = one && printf shared > outputs/from-parent"
        self.assertEqual((await self.execute())["exit_code"], 0)
        self.assertEqual((home / "projects/one/outputs/from-parent").read_text(), "shared")
        for run_id, thread, command in (
            (peer, "t2", "test $(cat outputs/from-parent) = shared && touch outputs/from-peer"),
            (other, "t3", "test $(cat input.txt) = two && test ! -e outputs/from-parent && test ! -e ../one/input.txt"),
        ):
            request = self.req.model_copy(update=dict(run_id=run_id, thread_id=thread, command_id=uuid4().hex, command=command))
            result = await service.execute(request, provider=self.provider, locks=self.locks, claim=self.claim)
            self.assertEqual(result["exit_code"], 0, result)
        self.assertTrue((home / "projects/one/outputs/from-peer").is_file())
        ids = [(await self.provider.run_containers(key))[key] for key in (rid, peer, other)]
        self.assertEqual(len(set(ids)), 3)
        for cid, name in zip(ids, ("one", "one", "two"), strict=True):
            info = await self.provider.client.inspect(cid)
            writable = [m["Source"] for m in info["Mounts"] if m["Type"] == "bind" and m["RW"]]
            self.assertEqual(writable, [str(home / "projects" / name)])
        await self.provider.client.remove(ids[0])
        self.assertEqual((home / "projects/one/outputs/from-parent").read_text(), "shared")

    @skipUnless(os.getenv("RUN_DOCKER_SANDBOX_TEST") == "1" and os.getenv("SANDBOX_TEST_POSTGRES_URL"), "requires Docker and PostgreSQL")
    async def test_real_same_user_parallel_runs_share_workspace_and_separate_containers(self):
        sessions, _, _, rid = await self.postgres_run()
        other = uuid4().hex
        self.use_real_engine(rid, other)
        async with sessions.begin() as db:
            db.add(AgentSession(id=2, uid=self.req.uid, thread_id="t2", agent_id="test", title="peer"))
            await db.flush()
            db.add(AgentRun(id=other, agent_session_id=2, uid=self.req.uid, thread_id="t2", agent_id="test"))
            await db.flush()
            await AgentRunRepository(db).set_running(other, worker_id=self.req.owner)
        self.req.command = "touch /tmp/own outputs/first; while [ ! -e outputs/second ]; do sleep 0.1; done"
        peer = self.req.model_copy(update={
            "run_id": other, "thread_id": "t2", "command_id": uuid4().hex,
            "command": "while [ ! -e outputs/first ]; do sleep 0.1; done; test ! -e /tmp/own && touch outputs/second",
        })
        async with asyncio.timeout(8):
            results = await asyncio.gather(self.execute(), service.execute(peer, provider=self.provider, locks=self.locks, claim=self.claim))
        self.assertEqual([result["exit_code"] for result in results], [0, 0])
        self.assertNotEqual((await self.provider.run_containers(rid))[rid], (await self.provider.run_containers(other))[other])

    @skipUnless(os.getenv("RUN_DOCKER_SANDBOX_TEST") == "1" and os.getenv("SANDBOX_TEST_POSTGRES_URL"), "requires Docker and PostgreSQL")
    async def test_real_cancel_reclaims_sleeping_process_before_timeout_and_preserves_workspace(self):
        sessions, _, _, rid = await self.postgres_run()
        self.use_real_engine(rid)
        self.req.command = "printf ready > outputs/ready && sleep 10 && touch outputs/too-late"
        task = asyncio.create_task(self.execute())
        output = self.root / "workspaces/alice/outputs"
        watcher = None
        try:
            async with asyncio.timeout(8):
                while not (output / "ready").exists():
                    if task.done():
                        self.fail(str(task.result()))
                    await asyncio.sleep(0.05)
                async with sessions.begin() as db:
                    await AgentRunRepository(db).request_cancel(rid)
                watcher = asyncio.create_task(worker._reconcile_commands(self.provider))
                while await self.provider.run_containers(rid):
                    await asyncio.sleep(0.05)
            self.assertFalse((output / "too-late").exists())
            self.assertEqual((output / "ready").read_text(), "ready")
            async with sessions.begin() as db:
                self.assertEqual((await db.get(AgentRun, rid)).agent_status, "cancel_requested")
        finally:
            if watcher is not None:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    @skipUnless(os.getenv("SANDBOX_TEST_POSTGRES_URL"), "requires a test PostgreSQL database")
    async def test_cancel_after_claim_before_first_exec(self):
        sessions, _, _, rid = await self.postgres_run()
        if os.getenv("RUN_DOCKER_SANDBOX_TEST") == "1":
            self.use_real_engine(rid)
        self.req.command = "touch outputs/too-late"
        start = self.provider.client.start

        async def cancel_during_start(cid):
            self.claim.assert_awaited_once()
            async with sessions.begin() as db:
                await AgentRunRepository(db).request_cancel(rid)
            await start(cid)

        with patch.object(self.provider.client, "start", side_effect=cancel_during_start), self.assertRaises(PermissionError):
            await self.execute()
        self.assertFalse(any(command["started"] for command in self.engine.commands.values()))
        self.assertFalse((self.root / "workspaces/alice/outputs/too-late").exists())

    @skipUnless(os.getenv("SANDBOX_TEST_POSTGRES_URL"), "requires a test PostgreSQL database")
    async def test_reused_container_cancel_between_exec_create_and_start(self):
        sessions, _, _, rid = await self.postgres_run()
        await self.execute()
        post = self.client.http.post

        async def cancel_after_registration(path, **kwargs):
            response = await post(path, **kwargs)
            if path.endswith("/exec"):
                async with sessions.begin() as db:
                    await AgentRunRepository(db).request_cancel(rid)
            return response

        with patch.object(self.client.http, "post", side_effect=cancel_after_registration), self.assertRaises(PermissionError):
            await self.execute()
        self.assertEqual([cmd["started"] for cmd in self.engine.commands.values()], [True, False])

    @skipUnless(os.getenv("SANDBOX_TEST_POSTGRES_URL"), "requires a test PostgreSQL database")
    async def test_start_locks_run_only_until_response_headers(self):
        sessions, _, _, rid = await self.postgres_run()
        locked = []
        post = self.engine.handle

        async def observe_start(request):
            if "/exec/" in request.url.path and request.url.path.endswith("/start"):
                async with sessions.begin() as db:
                    query = select(AgentRun).where(AgentRun.id == rid).with_for_update(skip_locked=True)
                    locked.append(await db.scalar(query) is None)
            return await post(request)

        async def cancel_while_reading(chunks, acknowledgement):
            async with asyncio.timeout(2), sessions.begin() as db:
                await AgentRunRepository(db).request_cancel(rid)
            return await _read_logs(chunks, acknowledgement)

        client = DockerClient("/test.sock", transport=httpx.MockTransport(observe_start))
        self.addAsyncCleanup(client.close)
        with patch.object(self.provider, "client", client), patch(
            "backend.sandbox.providers.docker.client._read_logs", side_effect=cancel_while_reading
        ):
            await self.execute()
        self.assertEqual(locked, [True])

    @skipUnless(os.getenv("SANDBOX_TEST_POSTGRES_URL"), "requires a test PostgreSQL database")
    async def test_cancel_during_output_reclaims_only_its_own_command(self):
        sessions, _, _, rid = await self.postgres_run()
        entered = asyncio.Event()
        released = asyncio.Event()

        async def wait_for_release(chunks, acknowledgement):
            entered.set()
            await released.wait()
            return await _read_logs(chunks, acknowledgement)

        with patch("backend.sandbox.providers.docker.client._read_logs", side_effect=wait_for_release):
            task = asyncio.create_task(self.execute())
            try:
                await asyncio.wait_for(entered.wait(), 5)
                async with sessions.begin() as db:
                    record = await db.get(DockerSandbox, rid)
                    self.assertEqual((await db.get(DockerCommand, self.req.command_id)).run_id, rid)
                    self.assertEqual(record.owner, self.req.owner)
                    await AgentRunRepository(db).request_cancel(rid)
                candidates = await docker_runtime.due_ids()
                self.assertEqual(candidates, [rid])
                await service.release_candidates(self.provider, candidates)
                self.assertEqual(await self.provider.run_containers(rid), {})
            finally:
                released.set()
                await task
        async with sessions() as db:
            self.assertIsNone(await db.get(DockerSandbox, rid))

    @skipUnless(os.getenv("SANDBOX_TEST_POSTGRES_URL"), "requires a test PostgreSQL database")
    async def test_unconfirmed_output_recovered_after_restart_and_late_notification_ignored(self):
        sessions, _, _, rid = await self.postgres_run()
        self.engine.logs = frame(b"broken")[:-1]
        with self.assertRaises(ValueError):
            await self.execute()
        old, = self.engine.containers
        self.assertEqual(await docker_runtime.due_ids(), [])
        failed_id = self.req.command_id
        with patch("backend.sandbox.providers.docker.commands.stop_command", side_effect=TimeoutError), self.assertLogs(service.logger, level="ERROR"):
            await service.cancel_pending_commands(self.provider)
        async with sessions() as db:
            self.assertTrue((await db.get(DockerCommand, failed_id)).cancel_requested)
        self.engine.logs = frame(b"ok")
        self.req.command_id = uuid4().hex
        with patch.object(config, "sandbox_container_max_execs", 1), self.assertRaises(DockerCapacityError):
            await self.execute()
        await self.execute()
        with patch("backend.sandbox.providers.docker.commands.stop_command", AsyncMock()) as stop:
            await service.cancel_pending_commands(self.provider)
            stop.assert_awaited_once_with(self.client, old, failed_id)
        await service.release_candidates(self.provider, [rid])
        self.assertEqual(set(self.engine.containers), {old})
        async with sessions() as db:
            row = await db.get(DockerSandbox, rid)
            self.assertIsNone(await db.get(DockerCommand, failed_id))
            self.assertFalse(row.cleanup_requested)

    @skipUnless(os.getenv("SANDBOX_TEST_POSTGRES_URL"), "requires a test PostgreSQL database")
    async def test_cleanup_retry_keeps_execution_fenced_until_docker_confirms_removal(self):
        sessions, _, _, rid = await self.postgres_run()
        await self.execute()
        async with sessions.begin() as db:
            self.assertTrue(await AgentRunRepository(db).release_for_retry(rid, worker_id=self.req.owner))

        with patch.object(runtime_cleanup, "session_context", sessions.begin), patch.object(
            runtime_cleanup, "enqueue_sandbox_release", AsyncMock()
        ) as publish:
            self.assertEqual(await runtime_cleanup.reconcile_pending_runtime_cleanups(), 1)
            publish.assert_awaited_once_with(rid)

        with patch.object(self.client, "remove", side_effect=httpx.ConnectError("offline")), self.assertLogs(
            service.logger, level="ERROR"
        ):
            await service.release_finished_sandboxes(self.provider, rid)
        async with sessions.begin() as db:
            repo = AgentRunRepository(db)
            self.assertTrue(await runtime_cleanup.has_pending_cleanup(db, self.req.thread_id))
            self.assertIsNone(await repo.set_running(rid, worker_id="next"))
            self.assertEqual([], await repo.recover_unclaimed_pending_runs())

        # 确认删除前，同一 Run 的下一次认领必须等待清理事务提交。
        deleting = asyncio.Event()
        finish = asyncio.Event()
        remove = self.client.remove

        async def slow_remove(cid):
            deleting.set()
            await finish.wait()
            await remove(cid)

        with patch.object(self.client, "remove", side_effect=slow_remove):
            task = asyncio.create_task(service.release_finished_sandboxes(self.provider))
            try:
                await asyncio.wait_for(deleting.wait(), timeout=5)
                async with sessions.begin() as db:
                    locked = select(AgentRun).where(AgentRun.id == rid).with_for_update(skip_locked=True)
                    self.assertIsNone(await db.scalar(locked))
            finally:
                finish.set()
                await task

        self.assertEqual(await self.provider.run_containers(rid), {})
        async with sessions.begin() as db:
            self.assertFalse(await runtime_cleanup.has_pending_cleanup(db, self.req.thread_id))
            self.assertIsNotNone(await AgentRunRepository(db).set_running(rid, worker_id="next"))

        # 前一次执行迟到的命令和回收通知都不能影响新的 owner。
        with self.assertRaises(PermissionError):
            await self.execute()
        self.req.owner = "next"
        await self.execute()
        current = await self.provider.run_containers(rid)
        self.assertIn(rid, current)
        await service.release_finished_sandboxes(self.provider, rid)
        self.assertEqual(await self.provider.run_containers(rid), current)

    @skipUnless(os.getenv("SANDBOX_TEST_POSTGRES_URL"), "requires a test PostgreSQL database")
    async def test_cleanup_notifications_are_isolated_and_do_not_clear_debt(self):
        sessions, _, _, rid = await self.postgres_run()
        async with sessions.begin() as db:
            await AgentRunRepository(db).set_agent_terminal(rid, status="failed", worker_id=self.req.owner)
            for key in ("other-1", "other-2"):
                db.add(AgentRun(
                    id=key, uid=self.req.uid, thread_id=self.req.thread_id, agent_session_id=1,
                    agent_id="test", agent_status="completed", runtime_cleanup_pending=True,
                ))
        with (
            patch.object(runtime_cleanup, "session_context", sessions.begin),
            patch.object(runtime_cleanup, "enqueue_sandbox_release", AsyncMock(
                side_effect=[ConnectionError("offline"), False, True],
            )) as publish,
            self.assertLogs(runtime_cleanup.logger, level="ERROR"),
            self.assertRaisesRegex(RuntimeError, "2 条"),
        ):
            await runtime_cleanup.reconcile_pending_runtime_cleanups()
        self.assertEqual([item.args[0] for item in publish.await_args_list], sorted([rid, "other-1", "other-2"]))
        async with sessions() as db:
            self.assertEqual(len(await AgentRunRepository(db).runtime_cleanup_ids()), 3)

    @skipUnless(os.getenv("SANDBOX_TEST_POSTGRES_URL"), "requires a test PostgreSQL database")
    async def test_release_reconciles_crash_between_container_deletion_and_commit(self):
        sessions, _, _, rid = await self.postgres_run()
        await self.execute()
        async with sessions.begin() as db:
            await AgentRunRepository(db).set_agent_terminal(rid, status="failed", worker_id=self.req.owner)
        cid = (await self.provider.run_containers(rid))[rid]
        await self.client.remove(cid)
        async with sessions() as db:
            self.assertTrue((await db.get(AgentRun, rid)).runtime_cleanup_pending)
        await service.release_finished_sandboxes(self.provider)
        async with sessions() as db:
            run = await db.get(AgentRun, rid)
            self.assertEqual(run.agent_status, "failed")
            self.assertFalse(run.runtime_cleanup_pending)

    @skipUnless(os.getenv("SANDBOX_TEST_POSTGRES_URL"), "requires a test PostgreSQL database")
    async def test_worker_crash_after_commit_before_release(self):
        sessions, url, schema, rid = await self.postgres_run()
        real_engine = os.getenv("RUN_DOCKER_SANDBOX_TEST") == "1"
        if real_engine:
            self.use_real_engine(rid)
        self.req.command = "printf saved > outputs/report.csv"
        result = await self.execute()
        if real_engine:
            self.assertEqual(result["exit_code"], 0, result)
        before = await self.provider.run_containers(rid)
        self.assertIn(rid, before)

        child = multiprocessing.get_context("spawn").Process(
            target=finish_run_and_crash, args=(url, schema, rid, self.req.owner)
        )
        child.start()
        try:
            await asyncio.to_thread(child.join, 45)
            self.assertEqual(child.exitcode, 73)
        finally:
            if child.is_alive():
                child.kill()
                await asyncio.to_thread(child.join)
            child.close()

        async with sessions() as db:
            saved = await db.get(AgentRun, rid)
            self.assertEqual(saved.agent_status, "completed")
            self.assertTrue(saved.runtime_cleanup_pending)
        self.assertEqual(await self.provider.run_containers(rid), before)
        sweep = asyncio.create_task(worker._reap_sandboxes(self.provider))
        try:
            async with asyncio.timeout(15):
                while True:
                    async with sessions() as db:
                        if not (await db.get(AgentRun, rid)).runtime_cleanup_pending:
                            break
                    await asyncio.sleep(0.05)
        finally:
            sweep.cancel()
            await asyncio.gather(sweep, return_exceptions=True)
        self.assertEqual(await self.provider.run_containers(rid), {})
        with self.assertRaises(PermissionError):
            await self.execute()
        self.assertEqual(await self.provider.run_containers(rid), {})
        if real_engine:
            self.assertEqual((self.root / "workspaces/alice/outputs/report.csv").read_text(), "saved")

    @skipUnless(os.getenv("SANDBOX_TEST_POSTGRES_URL") and os.getenv("SANDBOX_TEST_REDIS_URL"), "requires test PostgreSQL and Redis")
    async def test_arq_exec_and_terminal_release_without_sweep(self):
        """真实 ARQ 投递、消费和回执。停用巡检，保证只有终态通知能删除容器。"""
        from backend.worker import lease

        sessions, url, _, rid = await self.postgres_run()
        real_engine = os.getenv("RUN_DOCKER_SANDBOX_TEST") == "1"
        if real_engine:
            self.use_real_engine(rid)
        else:
            self.enterContext(patch.object(worker, "create_provider", return_value=self.provider))
        for key, value in {
            "database_url": url,
            "redis_url": os.environ["SANDBOX_TEST_REDIS_URL"],
            "sandbox_service_secret": SecretStr(uuid4().hex),
            "sandbox_queue_name": f"arq:sandbox-test:{rid}",
            "sandbox_max_jobs": 1,
        }.items():
            self.enterContext(patch.object(config, key, value))
        self.enterContext(patch.object(worker, "_reap_sandboxes", new_callable=AsyncMock))
        with patch.object(worker, "Worker", partial(worker.Worker, handle_signals=False)):
            consumer = worker.build_worker()
        task = asyncio.create_task(consumer.async_run())
        token = transport.run_owner.set(self.req.owner)
        try:
            async with asyncio.timeout(30):
                while consumer.pool is None or not await consumer.pool.exists(consumer.health_check_key):
                    if task.done():
                        await task
                        self.fail("ARQ stopped before becoming healthy")
                    await asyncio.sleep(0.05)
                context = SimpleNamespace(uid=self.req.uid, thread_id=self.req.thread_id, run_id=rid, skill_root=self.root / "skills/tool")
                if real_engine:
                    # 调用方退出时，已被领取的命令只能由独立巡检终止。此时唯一的 ARQ 名额仍在执行它。
                    ready = self.root / "workspaces/alice/outputs/claimed"
                    caller = asyncio.create_task(client.execute(context, "touch outputs/claimed && sleep 10 && touch outputs/late", 12))
                    try:
                        async with asyncio.timeout(8):
                            while not ready.exists():
                                if caller.done():
                                    self.fail(str(caller.result()))
                                await asyncio.sleep(0.05)
                    finally:
                        caller.cancel()
                        await asyncio.gather(caller, return_exceptions=True)
                    self.assertTrue(caller.cancelled())
                    async with asyncio.timeout(7):
                        while True:
                            async with sessions() as db:
                                if await db.scalar(select(DockerCommand.command_id).where(DockerCommand.run_id == rid)) is None:
                                    break
                            await asyncio.sleep(0.05)
                    self.assertFalse((ready.parent / "late").exists())
                reply = await client.execute(context, "printf queued > outputs/result && cat outputs/result", 10)
                self.assertEqual(reply["exit_code"], 0 if real_engine else 7, reply)
                self.assertEqual(reply["output"], "queued" if real_engine else "out\nerr")
                self.assertIn(rid, await self.provider.run_containers(rid))
                with patch.object(lease.postgres_manager, "get_async_session_context", sessions.begin):
                    status, changed = await lease.set_run_terminal(rid, status="completed", worker_id=self.req.owner)
                self.assertEqual((status, changed), ("completed", True))
                release = Job(f"sandbox-release:{rid}", consumer.pool, _queue_name=consumer.queue_name, _deserializer=transport.deserialize)
                await release.result(timeout=10, poll_delay=0.05)
                self.assertEqual(await self.provider.run_containers(rid), {})
                if real_engine:
                    self.assertEqual((self.root / "workspaces/alice/outputs/result").read_text(), "queued")
        finally:
            transport.run_owner.reset(token)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await consumer.close()

    @skipUnless(os.getenv("RUN_DOCKER_SANDBOX_TEST") == "1", "requires local Docker and pre-pulled python:3.13-slim")
    async def test_real_engine_workspace_and_exit(self):
        (self.root / "skills/tool").mkdir(parents=True)
        (self.root / "skills/tool/in").write_text("ok")
        r1, r2 = uuid4().hex, uuid4().hex
        self.use_real_engine(r1, r2)
        provider = self.provider

        async def run(rid, command, timeout=12):
            request = self.req.model_copy(update={"run_id": rid, "command": command, "command_id": uuid4().hex, "timeout": timeout})
            return await service.execute(request, provider=provider, locks=self.locks, claim=self.claim)

        result = await run(r1, "cat /skill/in > /tmp/data.csv && ! touch /skill/new && pwd && exit 7")
        self.assertEqual(result["exit_code"], 7, result)
        self.assertIn("/workspace", result["output"])
        cid = (await provider.run_containers(r1))[r1]
        result = await run(r1, "/bin/sleep 10", timeout=1)
        self.assertEqual(result["exit_code"], 124, result)
        result = await run(r1, "cat /tmp/data.csv > outputs/report.csv")
        self.assertEqual(result["exit_code"], 0, result)
        self.assertEqual((await provider.run_containers(r1))[r1], cid)
        self.assertFalse((self.root / "skills/tool/new").exists())

        result = await run(r2, "test ! -e /tmp/data.csv && cat outputs/report.csv")
        self.assertEqual((result["exit_code"], result["output"]), (0, "ok"))
        self.assertNotEqual((await provider.run_containers(r2))[r2], cid)
