"""独立沙箱服务、一次性领取和 Run 归属。无需实际连接 Cube。"""

import asyncio
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, patch

from cryptography.fernet import InvalidToken
from deepagents.backends.protocol import ExecuteResponse
from pydantic import SecretStr

from backend.configs import config
from backend.sandbox import client, service, transport, worker
from backend.sandbox.providers.cube.provider_service import SandboxProviderService
from backend.services.agent_service.backends.sandbox import SandboxServiceBackend
from backend.services.agent_service.base_context import BaseContext
from backend.services.agent_service.repositories.sandbox_settings import effective_limits


class SandboxServiceTest(IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, "save_dir", str(self.root)))
        self.enterContext(patch.object(config, "sandbox_service_secret", SecretStr("s" * 32)))
        self.enterContext(patch.object(config, "sandbox_queue_name", "arq:sandbox-test"))
        self.enterContext(patch.object(config, "sandbox_execute_timeout_seconds", 180))
        token = transport.run_owner.set("worker:attempt")
        self.addCleanup(transport.run_owner.reset, token)
        self.backend = SandboxServiceBackend(context=BaseContext(uid="u1", thread_id="t1", run_id="r1"))
        self.provider = SandboxProviderService(client=MagicMock(), redis_client=MagicMock())
        self.provider.get = MagicMock()
        self.provider.release = MagicMock()
        self.provider.acquire_async = AsyncMock(return_value="vm1")
        self.execute = self.provider.get.return_value.execute
        self.execute.return_value = ExecuteResponse(output="ok", exit_code=7, truncated=False)
        self.redis = MagicMock()
        self.redis.__aenter__.return_value = self.redis
        self.redis.exists = AsyncMock(return_value=True)
        self.requests = {}
        self.redis.set = AsyncMock(side_effect=lambda key, payload, **kw: self.requests.update({key: payload}))
        self.redis.delete = AsyncMock(side_effect=lambda key: self.requests.pop(key, None))
        self.redis.getex = AsyncMock(side_effect=lambda key, **kw: self.requests.get(key))
        self.redis.getdel = AsyncMock(side_effect=lambda key: self.requests.pop(key, None))
        self.redis.enqueue_job = AsyncMock()
        self.redis.enqueue_job.return_value.result = AsyncMock(side_effect=self.consume)
        self.pool = self.enterContext(patch.object(client, "create_pool", AsyncMock(return_value=self.redis)))
        self.auth = self.enterContext(patch.object(service, "_authorized", AsyncMock(return_value=True)))
        self.enterContext(patch.object(service, "get_session_maker", MagicMock()))
        self.enterContext(patch.object(service, "_session_settings", AsyncMock(return_value=(None, effective_limits(None)))))
        self.ctx = {"provider": self.provider, "locks": {}, "redis": self.redis}

    async def consume(self, **kwargs):
        args, options = self.redis.enqueue_job.await_args
        self.assertEqual(args[0], "execute_command")
        self.assertEqual(len(args), 2)
        self.assertEqual(options["_queue_name"], config.sandbox_queue_name)
        self.ctx["job_id"] = options["_job_id"]
        self.assertEqual(self.redis.set.await_args.args[0], transport.request_key(args[1]))
        return await worker.execute_command(self.ctx, args[1])

    async def test_fixed_probe_claims_encrypted_request_once_and_returns_only_flags(self):
        request = transport.EnvironmentProbe(kind="environment", command_id="b" * 32, uid="u1", environment={"TOKEN": "probe-secret"})
        self.execute.return_value = ExecuteResponse(output="[null]", exit_code=0, truncated=False)
        reply = await client.submit(request)
        self.assertEqual(reply, {"matches": {"TOKEN": False}})
        self.assertNotIn(b"probe-secret", self.redis.set.await_args.args[1])
        self.assertNotIn("probe-secret", self.execute.call_args.args[0])
        self.assertEqual(self.execute.call_args.kwargs["environment"], {"TOKEN": "probe-secret"})
        self.assertFalse(self.requests)
        replay = await worker.execute_command(self.ctx, request.command_id)
        self.assertEqual(replay["exit_code"], 1)
        self.execute.assert_called_once()

    async def test_environment_uses_encrypted_payload_and_masks_tool_output(self):
        env = {"MY_SECRET": "offline-probe-value"}
        token = transport.run_environment.set(("u1", env))
        self.addCleanup(transport.run_environment.reset, token)
        self.execute.return_value = ExecuteResponse(output="MY_SECRET=offline-probe-value", exit_code=0, truncated=False)
        response = await self.backend.aexecute("env")
        self.assertEqual(response.output, "MY_SECRET=••••")
        self.execute.assert_called_once_with("env", timeout=180, environment=env)
        self.assertNotIn(b"offline-probe-value", self.redis.set.await_args.args[1])
        self.assertNotIn("offline-probe-value", str(self.redis.enqueue_job.call_args))

    async def test_release_notification_uses_sandbox_queue_only_in_docker_mode(self):
        with patch.object(config, "sandbox_provider", "cube"):
            await client.enqueue_sandbox_release("r1")
        self.pool.assert_not_awaited()
        with patch.object(config, "sandbox_provider", "docker"):
            await client.enqueue_sandbox_release("r1")
            self.redis.enqueue_job.assert_awaited_once_with(
                "release_sandbox", "r1", _queue_name=config.sandbox_queue_name,
                _job_id="sandbox-release:r1", _expires=transport.QUEUE_SECONDS,
            )
            self.assertIs(self.pool.await_args.kwargs["job_serializer"], transport.serialize)
            self.redis.enqueue_job.side_effect = ConnectionError("offline")
            with self.assertLogs(client.logger, level="WARNING"):
                await client.enqueue_sandbox_release("r1")

    async def test_docker_cancelled_caller_withdraws_queue_key_before_marking_claimed_command(self):
        self.redis.enqueue_job.return_value.result.side_effect = asyncio.CancelledError
        seen = []

        async def mark(request):
            self.assertFalse(self.requests)
            seen.append(request.command_id)

        with patch.object(config, "sandbox_provider", "docker"), patch("backend.sandbox.docker_runtime.cancel_request", mark):
            with self.assertRaises(asyncio.CancelledError):
                await self.backend.aexecute("sleep 10")
        self.assertEqual(seen, [self.redis.enqueue_job.await_args.args[1]])

    async def test_only_id_queued_timeout_capped_and_replay_denied(self):
        reply = await self.backend.aexecute("private-command", timeout=500)
        self.assertEqual((reply.exit_code, reply.output), (7, "ok"))
        self.execute.assert_called_once_with("private-command", timeout=180)
        self.assertNotIn("private-command", str(self.redis.enqueue_job.call_args))
        self.assertNotIn(b"private-command", self.redis.set.await_args.args[1])
        self.provider.acquire_async.assert_awaited_once_with(
            "u1", "t1", skill_root=self.root / "skills", workdir=None, idle_timeout=config.sandbox_idle_timeout_seconds,
        )
        self.provider.release.assert_called_once_with("vm1")
        self.assertEqual(self.auth.await_count, 2)
        key = self.redis.set.await_args.args[0]
        self.redis.getex.assert_awaited_once_with(key, ex=transport.SETUP_SECONDS)
        self.redis.getdel.assert_awaited_once_with(key)
        self.assertEqual(self.auth.await_args.args[0].owner, "worker:attempt")
        replay = await worker.execute_command(self.ctx, self.redis.enqueue_job.await_args.args[1])
        self.assertEqual(replay["exit_code"], 1)
        self.execute.assert_called_once()

    async def test_no_dispatch_when_no_service_or_unsafe_settings(self):
        self.redis.exists.return_value = False
        self.assertEqual((await self.backend.aexecute("pwd")).exit_code, 1)
        self.redis.enqueue_job.assert_not_called()
        for key, value in [("sandbox_queue_name", config.arq_queue_name), ("sandbox_service_secret", SecretStr(""))]:
            with self.subTest(key=key), patch.object(config, key, value), self.assertRaises(ValueError):
                worker.build_worker()
        self.assertEqual(self.pool.await_count, 1)

    async def test_denied_before_acquisition_or_while_vm_wakes(self):
        self.auth.side_effect = [False, True, False]
        self.assertEqual((await self.backend.aexecute("first")).exit_code, 1)
        self.provider.acquire_async.assert_not_called()
        self.assertEqual((await self.backend.aexecute("second")).exit_code, 1)
        self.provider.release.assert_called_once_with("vm1")
        self.execute.assert_not_called()

    async def test_setup_timeout_includes_per_user_lock(self):
        lock = self.ctx["locks"]["u1"] = asyncio.Lock()
        async with lock:
            with patch.object(service, "SETUP_SECONDS", 0.005):
                result = await asyncio.wait_for(self.backend.aexecute("late"), timeout=1)
        self.assertIn("TimeoutError", result.output)
        self.provider.acquire_async.assert_not_called()
        self.execute.assert_not_called()

    async def test_worker_cancellation_discards_pending_payload(self):
        self.redis.enqueue_job.return_value.result.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await self.backend.aexecute("queued")
        self.redis.delete.assert_awaited_once_with(self.redis.set.await_args.args[0])

    async def cancel_during_setup(self, ready: asyncio.Event) -> asyncio.Task:
        async def wait_for_result(**kwargs):
            # ARQ 消费者是独立任务，调用方退出不会取消消费者协程。
            nonlocal consumer
            consumer = asyncio.create_task(self.consume())
            return await asyncio.shield(consumer)

        consumer = None
        self.redis.enqueue_job.return_value.result.side_effect = wait_for_result
        caller = asyncio.create_task(self.backend.aexecute("cancelled"))
        await asyncio.wait_for(ready.wait(), timeout=2)
        caller.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await caller
        self.assertFalse(self.requests)
        assert consumer is not None
        return consumer

    async def test_caller_cancellation_during_vm_setup_prevents_execution(self):
        acquiring = asyncio.Event()
        resume = asyncio.Event()

        async def acquire(*args, **kwargs):
            acquiring.set()
            await resume.wait()
            return "vm1"

        self.provider.acquire_async.side_effect = acquire
        consumer = await self.cancel_during_setup(acquiring)
        resume.set()
        reply = await asyncio.wait_for(consumer, timeout=2)
        self.assertEqual(reply["exit_code"], 1)
        self.assertEqual(self.auth.await_count, 2)
        self.provider.release.assert_called_once_with("vm1")
        self.execute.assert_not_called()

    async def test_caller_cancellation_while_waiting_for_user_lock_prevents_execution(self):
        loaded = asyncio.Event()

        def load(key, **kwargs):
            loaded.set()
            return self.requests.get(key)

        self.redis.getex.side_effect = load
        lock = self.ctx["locks"]["u1"] = asyncio.Lock()
        async with lock:
            consumer = await self.cancel_during_setup(loaded)
            self.provider.acquire_async.assert_not_called()
        reply = await asyncio.wait_for(consumer, timeout=2)
        self.assertEqual(reply["exit_code"], 1)
        self.execute.assert_not_called()

    async def test_claim_timeout_cleans_up_without_executing(self):
        async def stall(key):
            await asyncio.Event().wait()

        self.redis.getdel.side_effect = stall
        with patch.object(service, "SETUP_SECONDS", 0.05):
            reply = await asyncio.wait_for(self.backend.aexecute("stalled"), timeout=2)
        self.assertIn("TimeoutError", reply.output)
        self.assertFalse(self.requests)
        self.redis.getdel.assert_awaited_once()
        self.provider.release.assert_called_once_with("vm1")
        self.execute.assert_not_called()

    async def test_changed_payload_fails_closed(self):
        self.redis.getdel.side_effect = lambda key: b"changed"
        reply = await self.backend.aexecute("replaced")
        self.assertIn("PermissionError", reply.output)
        self.provider.release.assert_called_once_with("vm1")
        self.execute.assert_not_called()

    async def test_failure_releases_reference_without_retry(self):
        self.execute.side_effect = TimeoutError("lost")
        result = await self.backend.aexecute("side-effect")
        self.assertEqual(result.exit_code, 1)
        self.assertNotIn("side-effect", result.output)
        self.execute.assert_called_once()
        self.provider.release.assert_called_once_with("vm1")

    async def test_utf8_result_budget(self):
        self.execute.return_value = ExecuteResponse(output="文" * 50000, exit_code=0, truncated=False)
        result = await self.backend.aexecute("verbose")
        self.assertTrue(result.truncated)
        self.assertEqual(result.output, "文" * (transport.MAX_OUTPUT_BYTES // 3))

    async def test_queue_codec_authenticates_jobs_and_results(self):
        payload = transport.serialize({"f": "execute_command", "a": ["id"]})
        self.assertEqual(transport.deserialize(payload)["a"], ["id"])
        with self.assertRaises(InvalidToken):
            transport.deserialize(b"forged")
        with patch.object(config, "sandbox_service_secret", SecretStr("x" * 32)), self.assertRaises(InvalidToken):
            transport.deserialize(payload)

    async def test_run_owner_identity_and_status_are_checked(self):
        request = SimpleNamespace(run_id="r1", owner="owner", uid="u1", thread_id="t1", skill_view=False)
        with patch.object(service, "get_session_maker"), patch.object(service, "AgentRunRepository") as factory:
            repo = factory.return_value
            repo.get_run = AsyncMock(return_value=SimpleNamespace(agent_status="running", uid="u1", thread_id="t1", agent_id="LeaderAgent"))
            repo.check_run_stopped = AsyncMock(return_value=SimpleNamespace(stopped=False))
            self.assertTrue(await self.auth_original(request))
            repo.check_run_stopped.assert_awaited_once_with("r1", worker_id="owner")
            request.skill_view = True
            request.skill_dir = service.skill_view_path("u1", "child").name
            self.assertFalse(await self.auth_original(request))
            request.skill_dir = service.skill_view_path("u1", "LeaderAgent").name
            self.assertTrue(await self.auth_original(request))
            repo.check_run_stopped.return_value.stopped = True
            self.assertFalse(await self.auth_original(request))
            repo.check_run_stopped.return_value.stopped = False
            for attr, value in [("uid", "u2"), ("thread_id", "t2"), ("agent_status", "cancel_requested")]:
                with self.subTest(attr=attr), patch.object(repo.get_run.return_value, attr, value):
                    self.assertFalse(await self.auth_original(request))

    auth_original = staticmethod(service._authorized)
