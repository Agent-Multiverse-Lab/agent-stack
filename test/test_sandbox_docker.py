"""通过 Docker Engine 的 HTTP 边界验证命令生命周期，无需本机守护进程。"""

import asyncio
import json
import os
import runpy
import struct
import tempfile
from pathlib import Path
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import AsyncMock, patch

import httpx
from pydantic import SecretStr

from backend.sandbox import service, worker
from backend.sandbox.providers.docker.client import DockerClient, _read_logs
from backend.sandbox.providers.docker.provider import DockerProvider
from backend.sandbox.providers.factory import create_provider
from backend.configs import config
from backend.sandbox.transport import MAX_OUTPUT_BYTES, ExecutionRequest

CID = "a" * 64


def frame(data, stream=1):
    return struct.pack(">B3xI", stream, len(data)) + data


class DockerSandboxTest(IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for key, value in {
            "save_dir": str(self.root),
            "sandbox_provider": "docker",
            "sandbox_docker_host_save_dir": "/host/shared",
            "sandbox_docker_image": "python:3.13-slim",
            "sandbox_docker_socket": "/var/run/docker.sock",
            "sandbox_execute_timeout_seconds": 12,
            "cube_template_id": "",
        }.items():
            self.enterContext(patch.object(config, key, value))
        self.calls = []
        self.status = 201
        self.cid = CID
        self.fail_wait = False
        self.started = asyncio.Event()
        self.resume = asyncio.Event()
        self.resume.set()
        self.logs = frame(b"out\n") + frame(b"err", 2)
        self.client = DockerClient(config.sandbox_docker_socket, transport=httpx.MockTransport(self.handle))
        self.addAsyncCleanup(self.client.close)
        self.provider = DockerProvider(client=self.client)
        self.req = ExecutionRequest(command_id="a" * 32, run_id="run", owner="worker", uid="alice", thread_id="t1", skill_dir="tool", command="echo '$USER'", timeout=99)
        self.auth = self.enterContext(patch.object(service, "_authorized", AsyncMock(return_value=True)))
        self.claim = AsyncMock(side_effect=lambda: self.calls.append("claim"))

    async def handle(self, request):
        path = request.url.path
        if path.endswith("/create"):
            self.calls.append("create")
            self.name = request.url.params["name"]
            self.spec = json.loads(request.content)
            self.started.set()
            await self.resume.wait()
            if self.status == 0:
                raise httpx.ReadError("lost")
            return httpx.Response(self.status, json={"Id": self.cid})
        if request.method == "DELETE":
            self.calls.append("remove")
            self.removed = path.split("/")[-1]
            self.assertEqual(dict(request.url.params), {"force": "1", "v": "1"})
            return httpx.Response(204)
        self.assertTrue(path.startswith(f"/v1.45/containers/{CID}/"))
        action = path.split("/")[-1]
        self.calls.append(action)
        if action == "start":
            return httpx.Response(204)
        if action == "wait":
            if self.fail_wait:
                raise httpx.ReadTimeout("lost")
            return httpx.Response(200, json={"StatusCode": 7})
        self.assertEqual(action, "logs")
        return httpx.Response(200, content=self.logs)

    async def execute(self):
        return await service.execute(self.req, provider=self.provider, locks={}, claim=self.claim)

    async def test_prepare_claim_run_and_remove(self):
        result = await self.execute()
        self.assertEqual(self.calls, ["create", "claim", "start", "wait", "logs", "remove"])
        self.assertEqual(self.removed, CID)
        self.assertEqual(self.auth.await_count, 2)
        self.assertEqual(result, dict(command_id=self.req.command_id, output="out\nerr", exit_code=7, truncated=False))
        self.assertEqual(self.spec["Cmd"][-1], self.req.command)
        self.assertIn("12s", self.spec["Cmd"])
        self.assertEqual(self.spec["WorkingDir"], "/workspace")
        host = self.spec["HostConfig"]
        self.assertEqual(host["NetworkMode"], "none")
        self.assertTrue(host["ReadonlyRootfs"])
        self.assertEqual(host["CapDrop"], ["ALL"])
        self.assertEqual(
            [(m["Source"], m["Target"], m["ReadOnly"]) for m in host["Mounts"]],
            [
                ("/host/shared/workspaces/alice", "/workspace", False),
                ("/host/shared/skills/tool", "/skill", True),
            ],
        )
        self.assertNotIn("docker.sock", str(self.spec))
        self.assertNotIn("SANDBOX_SERVICE_SECRET", str(self.spec))
        self.assertTrue((self.root / "workspaces/alice/outputs").is_dir())
        name = self.name
        await self.execute()
        self.assertNotEqual(name, self.name)

    async def test_revoked_lease_or_claim_never_starts_container(self):
        self.auth.side_effect = [True, False, True, True]
        with self.assertRaises(PermissionError):
            await self.execute()
        self.claim.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            await self.execute()
        self.assertEqual(self.calls, ["create", "remove"] * 2)

    async def test_cancellation_during_create_waits_for_id_and_preserves_conflict(self):
        for status in (201, 409, 0):
            with self.subTest(status=status):
                self.calls.clear()
                self.started.clear()
                self.resume.clear()
                self.status = status
                task = asyncio.create_task(self.execute())
                await asyncio.wait_for(self.started.wait(), timeout=2)
                task.cancel()
                self.resume.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertEqual(self.calls, ["create", "remove"] if status != 409 else ["create"])

    async def test_cancel_running_container_removes_once(self):
        waiting = asyncio.Event()

        async def wait(*args):
            waiting.set()
            await asyncio.Event().wait()

        with patch.object(self.client, "run", side_effect=wait):
            task = asyncio.create_task(self.execute())
            await asyncio.wait_for(waiting.wait(), timeout=2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(self.calls, ["create", "claim", "remove"])

    async def test_unknown_create_result_cleans_by_unique_name(self):
        self.cid = ""
        with self.assertRaises(ValueError):
            await self.execute()
        self.assertEqual(self.calls, ["create", "remove"])
        self.assertEqual(self.removed, self.name)

    async def test_timeout_and_malformed_output_release_without_restarting(self):
        self.fail_wait = True
        with self.assertRaises(httpx.ReadTimeout):
            await self.execute()
        self.assertEqual(self.calls, ["create", "claim", "start", "wait", "remove"])
        self.fail_wait = False
        self.logs = frame(b"broken")[:-1]
        with self.assertRaises(ValueError):
            await self.execute()
        self.assertEqual(self.calls[-1], "remove")

    async def test_logs_split_across_frames_and_utf8_budget(self):
        async def chunks():
            for byte in frame("文".encode()) + frame(b"!", 2):
                yield bytes([byte])

        self.assertEqual(await _read_logs(chunks()), ("文!", False))
        self.logs = frame("文".encode() * (MAX_OUTPUT_BYTES // 3 + 1))
        result = await self.execute()
        self.assertTrue(result["truncated"])
        self.assertEqual(result["output"], "文" * (MAX_OUTPUT_BYTES // 3))

    async def test_invalid_paths_rejected_before_daemon(self):
        for field, value in (("uid", "a/b"), ("skill_dir", "../other")):
            with patch.object(self.req, field, value), self.assertRaises(ValueError):
                await self.execute()
        self.provider.host_dir = "relative"
        with self.assertRaises(ValueError):
            await self.execute()
        self.assertFalse(self.calls)

    async def test_worker_uses_only_selected_provider_and_real_entrypoint(self):
        ctx = {}
        with patch.object(config, "sandbox_service_secret", SecretStr("s" * 32)), patch.object(config, "database_url", "postgres://test"):
            await worker.startup(ctx)
            self.assertIsInstance(ctx["provider"], DockerProvider)
            await ctx["provider"].shutdown_async()
        with patch.object(config, "sandbox_provider", "cube"), self.assertRaisesRegex(RuntimeError, "CUBE_TEMPLATE_ID"):
            create_provider()
        with patch.object(config, "sandbox_provider", "unknown"), self.assertRaises(ValueError):
            create_provider()
        with patch.object(worker, "build_worker") as build, patch("logging.config.dictConfig") as configure:
            runpy.run_module("backend.sandbox.main", run_name="__main__")
            configure.assert_called_once()
            build.return_value.run.assert_called_once()

    @skipUnless(os.getenv("RUN_DOCKER_SANDBOX_TEST") == "1", "requires local Docker and pre-pulled python:3.13-slim")
    async def test_real_engine_workspace_and_exit(self):
        (self.root / "skills/tool").mkdir(parents=True)
        (self.root / "skills/tool/in").write_text("ok")
        with patch.object(config, "sandbox_docker_host_save_dir", str(self.root)), patch.object(config, "sandbox_docker_socket", os.getenv("SANDBOX_DOCKER_SOCKET", "/var/run/docker.sock")):
            provider = DockerProvider()
            self.addAsyncCleanup(provider.shutdown_async)
            self.req.command = "cat /skill/in > outputs/check && ! touch /skill/new && pwd && exit 7"
            result = await service.execute(self.req, provider=provider, locks={}, claim=self.claim)
            self.assertEqual(result["exit_code"], 7, result)
            self.assertIn("/workspace", result["output"])
            self.assertEqual((self.root / "workspaces/alice/outputs/check").read_text(), "ok")
            self.assertFalse((self.root / "skills/tool/new").exists())
