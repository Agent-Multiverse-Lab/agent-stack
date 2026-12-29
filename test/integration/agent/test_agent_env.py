"""离线 HTTP、ORM 加密、命令进程和两种沙箱适配器。"""

import importlib
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from alembic.migration import MigrationContext
from alembic.operations import Operations
from cryptography.fernet import Fernet
from fastapi import FastAPI
from pydantic import SecretStr, ValidationError
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session

from backend.api.dependencies.auth import get_current_user
from backend.api.router.identity.agent_env import router
from backend.configs import config
from backend.infrastructure.database import User, get_db
from backend.infrastructure.database.models import AgentEnvironment
from backend.sandbox import client, probe, transport
from backend.sandbox.environment import validate_environment
from backend.sandbox.providers.cube.sandbox_backend import CubeSandboxBackend
from backend.sandbox.providers.docker.client import DockerClient
from backend.sandbox.providers.docker.provider import DockerCapacityError, DockerProvider
from backend.services.agent_service import environment as agent_env
from backend.worker.jobs import agent_run
from backend.worker.jobs.agent_env import probe_agent_environment
from test.integration.services.test_sandbox_docker import Engine

PATH = "/api/auth/me/agent-env"


class EnvironmentApiTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.object(config, "model_credential_key", SecretStr(Fernet.generate_key().decode())))
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        User.__table__.create(self.engine)
        self.migration = importlib.import_module("migrate.versions.0070_agent_env")
        with self.engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
            self.migration.upgrade()
        with Session(self.engine) as session:
            for uid in ("alice", "bob"):
                session.add(User(uid=uid, email=f"{uid}@example.test", password_hash="unused"))
            session.commit()

        self.app = FastAPI()
        self.app.include_router(router, prefix="/api")
        self.app.dependency_overrides[get_db] = self.db
        self.uid = "alice"
        self.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(uid=self.uid)
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test")
        self.addAsyncCleanup(self.http.aclose)

    async def db(self):
        """无外部服务，使用真实 SQLite SQL 和类型转换，仅适配异步会话接口。"""
        with Session(self.engine, expire_on_commit=False) as session:
            yield SimpleNamespace(
                scalar=AsyncMock(side_effect=session.scalar), get=AsyncMock(side_effect=session.get),
                add=session.add, commit=AsyncMock(side_effect=session.commit),
            )

    async def put(self, revision, **env):
        return await self.http.put(PATH, json={"revision": revision, "env": env})

    async def test_save_mask_merge_delete_and_account_isolation(self):
        self.assertEqual((await self.http.get(PATH)).json(), {"names": [], "revision": 0})
        saved = await self.put(0, TOKEN="private-value", REGION="cn")
        self.assertEqual(saved.json(), {"names": ["REGION", "TOKEN"], "revision": 1})
        with self.engine.connect() as connection:
            raw = connection.scalar(text("SELECT variables FROM agent_environment"))
        self.assertIn("enc:v1:", raw)
        self.assertNotIn("private-value", raw)
        self.assertNotIn("TOKEN", raw)
        self.uid = "bob"
        self.assertEqual((await self.http.get(PATH)).json()["names"], [])
        self.assertEqual((await self.put(0, TOKEN=None)).status_code, 422)
        self.assertEqual((await self.put(0, TOKEN="other")).status_code, 200)
        self.uid = "alice"
        self.assertEqual((await self.put(1, TOKEN=None, REGION="us")).json()["revision"], 2)
        self.assertEqual((await self.put(2, TOKEN=None, REGION=None)).json()["revision"], 2)
        self.assertEqual((await self.put(1)).status_code, 409)
        with Session(self.engine) as session:
            self.assertEqual(session.get(AgentEnvironment, "alice").variables, {"TOKEN": "private-value", "REGION": "us"})
            self.assertEqual(session.get(AgentEnvironment, "bob").variables, {"TOKEN": "other"})
        self.assertEqual((await self.put(2)).json(), {"names": [], "revision": 3})
        self.assertEqual((await self.http.get(PATH)).json()["names"], [])
        with self.engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
            self.migration.downgrade()
            self.assertFalse(inspect(connection).has_table("agent_environment"))

    async def test_missing_encryption_key_fails_before_database_flush(self):
        with patch.object(config, "model_credential_key", SecretStr("")):
            response = await self.put(0, TOKEN="must-not-be-logged")
            self.assertEqual(response.status_code, 503)
            self.assertNotIn("must-not-be-logged", response.text)
        self.assertEqual((await self.http.get(PATH)).json()["revision"], 0)

    async def test_forbidden_inputs_do_not_echo_secrets_or_modify_storage(self):
        for body in (
            {"uid": "bob", "revision": 0, "env": {"TOKEN": "sensitive"}},
            {"revision": 0, "env": {"TOKEN": ["sensitive"]}},
            {"revision": 0, "env": {"LD_PRELOAD": "sensitive"}},
            {"revision": 0, "env": {"TOKEN": "sensitive\0"}},
        ):
            response = await self.http.put(PATH, json=body)
            self.assertEqual(response.status_code, 422)
            self.assertNotIn("sensitive", response.text)
        self.assertEqual((await self.http.get(PATH)).json()["revision"], 0)
        del self.app.dependency_overrides[get_current_user]
        self.assertEqual((await self.http.get(PATH)).status_code, 401)
        self.assertEqual((await self.put(0, TOKEN="x")).status_code, 401)
        self.assertEqual((await self.http.post(PATH + "/verify")).status_code, 401)

    async def test_verify_stale_missing_or_malformed_results_never_report_success(self):
        await self.put(0, TOKEN="never-in-queue")
        pool = AsyncMock()
        self.enterContext(patch.object(agent_env, "get_arq_pool", AsyncMock(return_value=pool)))
        result = pool.enqueue_job.return_value.result
        result.return_value = {"TOKEN": False}
        response = await self.http.post(PATH + "/verify")
        self.assertEqual(response.json()["matches"], {"TOKEN": False})
        self.assertEqual(pool.enqueue_job.await_args.args, ("probe_agent_environment", "alice", 1))
        for invalid in (None, {}, {"TOKEN": "never-in-queue"}):
            result.return_value = invalid
            response = await self.http.post(PATH + "/verify")
            self.assertEqual(response.status_code, 503)
            self.assertNotIn("never-in-queue", response.text)

        async def changed(**kwargs):
            await self.put(1, TOKEN="changed")
            return {"TOKEN": True}

        result.side_effect = changed
        self.assertEqual((await self.http.post(PATH + "/verify")).status_code, 409)

    async def test_run_snapshot_and_probe_reload_are_separate(self):
        await self.put(0, TOKEN="initial")
        sessions = asynccontextmanager(self.db)
        self.enterContext(patch.object(agent_run.postgres_manager, "get_async_session_context", sessions))
        self.enterContext(patch("backend.worker.jobs.agent_env.get_session_maker", return_value=sessions))
        token = transport.run_environment.set(None)
        self.addCleanup(transport.run_environment.reset, token)
        await agent_run._get_user("alice")
        await self.put(1, TOKEN="later")
        self.assertEqual(transport.run_environment.get(), ("alice", {"TOKEN": "initial"}))
        with patch("backend.worker.jobs.agent_env.submit", AsyncMock(return_value={"matches": {"TOKEN": True}})) as submit:
            self.assertIsNone(await probe_agent_environment({}, "alice", 1))
            submit.assert_not_awaited()
            self.assertEqual(await probe_agent_environment({}, "alice", 2), {"TOKEN": True})
            self.assertEqual(submit.await_args.args[0].environment, {"TOKEN": "later"})
        await agent_run._get_user("alice")
        self.assertEqual(transport.run_environment.get(), ("alice", {"TOKEN": "later"}))


class EnvironmentRuntimeTest(unittest.IsolatedAsyncioTestCase):
    def test_limits_and_system_controls(self):
        for key in ("X-Y", "0X", "", "A" * 129, "Path", "HOME", "LD_PRELOAD", "BASH_ENV", "PYTHONPATH", "IFS", "NODE_OPTIONS", "https_proxy", "JWT_SECRET", "SANDBOX_SERVICE_SECRET"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_environment({key: "x"})
        for values in ({"K": "x" * 32769}, {f"K{i}": "" for i in range(201)}, {f"K{i}": "界" * 25000 for i in range(2)}):
            with self.assertRaises(ValueError):
                validate_environment(values)
        validate_environment({"_VALID": "", "key": "x" * 32768})

    async def test_probe_uses_real_process_and_only_returns_flags(self):
        env = {"MY_KEY": "$(echo ignored)\nkeep='值'", "MISSING": "", "EMPTY": ""}
        request = transport.EnvironmentProbe(kind="environment", uid="u", command_id="a" * 32, environment=env)
        with self.assertRaises(ValidationError):
            transport.sandbox_request.validate_python({**request.model_dump(), "command": "arbitrary"})
        with self.assertRaises(ValidationError):
            transport.sandbox_request.validate_python({**request.model_dump(), "timeout": 9999})

        async def execute(command_id, command, timeout, environment):
            self.assertNotIn(env["MY_KEY"], command)
            # 离线测试仅执行实现内的固定 Python 探测程序，模拟 shell 丢失一个变量。
            child_env = {k: v for k, v in environment.items() if k != "MISSING"}
            child_env["PATH"] = os.path.dirname(sys.executable)
            completed = subprocess.run(
                shlex.split(command), env=child_env, capture_output=True, timeout=timeout, check=True,
            )
            self.assertNotIn(env["MY_KEY"].encode(), completed.stdout)
            return SimpleNamespace(output=completed.stdout, exit_code=0, truncated=False)

        with patch.object(config, "sandbox_provider", "docker"):
            result = await probe.probe_environment(request, SimpleNamespace(probe=execute), {})
        self.assertEqual(result, {"command_id": "a" * 32, "matches": {"MY_KEY": True, "MISSING": False, "EMPTY": True}})

    async def test_docker_exec_and_cube_command_do_not_change_container_or_host(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, "save_dir", str(root)))
        engine = Engine()
        provider = DockerProvider(client=DockerClient("/test.sock", transport=httpx.MockTransport(engine.handle)))
        self.addAsyncCleanup(provider.shutdown_async)
        env = {"PERSONAL_EXAMPLE": "secret; echo hi"}
        async with provider.prepare("alice", "t", run_id="r", skill_root=root / "skills", command="pwd", timeout=5, owner="w", command_id="a" * 32, environment=env) as launch:
            await launch(nullcontext())
        spec = next(iter(engine.commands.values()))["spec"]
        self.assertEqual(spec["Env"], ["PERSONAL_EXAMPLE=secret; echo hi"])
        self.assertNotIn(env["PERSONAL_EXAMPLE"], str(spec["Cmd"]))
        self.assertNotIn(env["PERSONAL_EXAMPLE"], str(engine.containers))

        sdk = MagicMock()
        CubeSandboxBackend._run(sdk, "pwd", 5, env)
        self.assertEqual(sdk.commands.run.call_args.kwargs["envs"], env)
        self.assertNotIn(env["PERSONAL_EXAMPLE"], str(sdk.commands.run.call_args.args))
        self.assertNotIn("PERSONAL_EXAMPLE", os.environ)
        with self.assertRaises(ValueError):
            CubeSandboxBackend._run(sdk, "pwd", 5, {"LD_PRELOAD": "x"})
        with self.assertRaises(ValueError):
            await provider.client.execute("x", [], 5, guard=nullcontext(), environment={"PATH": "x"})

    async def test_docker_probe_is_unmounted_bounded_and_removed_on_failure(self):
        engine = Engine()
        provider = DockerProvider(client=DockerClient("/test.sock", transport=httpx.MockTransport(engine.handle)))
        self.addAsyncCleanup(provider.shutdown_async)
        self.enterContext(patch.object(config, "sandbox_container_max_containers", 1))
        sessions = MagicMock()
        sessions.begin.return_value = nullcontext(AsyncMock())
        self.enterContext(patch("backend.sandbox.providers.docker.provider.get_session_maker", return_value=sessions))

        async def fail(cid, args, timeout, **kwargs):
            spec = engine.containers[cid]["Config"]
            self.assertTrue(spec["HostConfig"]["AutoRemove"])
            self.assertEqual(spec["HostConfig"]["Mounts"], [])
            self.assertNotIn("private-key", str(spec))
            self.assertEqual(kwargs["environment"], {"TOKEN": "private-key"})
            with self.assertRaises(DockerCapacityError):
                await provider._check_capacity(0)
            raise TimeoutError

        with patch.object(provider.client, "execute", side_effect=fail), self.assertRaises(TimeoutError):
            await provider.probe("b" * 32, "probe", 5, {"TOKEN": "private-key"})
        self.assertEqual(engine.containers, {})

    async def test_command_cannot_reuse_another_accounts_snapshot(self):
        token = transport.run_environment.set(("alice", {"TOKEN": "protected"}))
        self.addCleanup(transport.run_environment.reset, token)
        with self.assertRaises(PermissionError):
            await client.execute(SimpleNamespace(uid="bob", thread_id="t", skill_root=None), "pwd", 5)
