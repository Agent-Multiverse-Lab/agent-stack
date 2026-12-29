"""真实 PostgreSQL、Redis 和 ARQ 上的沙箱任务交付与撤销。"""

import asyncio
import os
import tempfile
from pathlib import Path
from unittest import skipUnless
from uuid import uuid4

from arq.connections import RedisSettings, create_pool
from arq.constants import health_check_key_suffix, job_key_prefix, result_key_prefix
from arq.worker import Worker
from pydantic import SecretStr

from backend.configs import config
from backend.infrastructure.database.models import AgentRun, AgentSession
from backend.sandbox import client, docker_runtime, service, transport, worker
from backend.sandbox.providers.docker.provider import DockerProvider
from backend.services.agent_service.backends.sandbox import SandboxServiceBackend
from backend.services.agent_service.base_context import BaseContext
from backend.services.agent_service.repositories import AgentRunRepository
from test.integration.services.sandbox_case import REDIS, SandboxCase


class SandboxServiceTest(SandboxCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.queue = "sandbox-test:" + uuid4().hex
        self.run_id = uuid4().hex
        self.health = self.queue + health_check_key_suffix
        self.configure(
            save_dir=str(self.root), sandbox_provider="docker", sandbox_queue_name=self.queue,
            sandbox_service_secret=SecretStr(uuid4().hex), sandbox_execute_timeout_seconds=15,
            sandbox_docker_host_save_dir=str(self.root), sandbox_docker_image="python:3.13-slim",
            sandbox_docker_socket=str(self.root / "unavailable.sock"),
        )
        async with self.sessions.begin() as db:
            db.add(AgentSession(id=1, uid="alice", thread_id="t1", agent_id="agent", title="test"))
            await db.flush()
            db.add(AgentRun(id=self.run_id, agent_session_id=1, uid="alice", thread_id="t1", agent_id="agent"))
            await db.flush()
            await AgentRunRepository(db).set_running(self.run_id, worker_id="owner")
        self.addCleanup(transport.run_owner.reset, transport.run_owner.set("owner"))
        self.backend = SandboxServiceBackend(context=BaseContext(uid="alice", thread_id="t1", run_id=self.run_id))
        self.redis = await create_pool(
            RedisSettings.from_dsn(REDIS), job_serializer=transport.serialize, job_deserializer=transport.deserialize,
        )
        self.addAsyncCleanup(self.redis.aclose)
        self.addAsyncCleanup(self.redis.delete, self.health, self.queue)
        self.provider = DockerProvider()
        self.addAsyncCleanup(self.provider.shutdown_async)
        self.locks = {}
        self.consumer = Worker(
            functions=[worker.execute_command], queue_name=self.queue, redis_pool=self.redis, handle_signals=False,
            job_serializer=transport.serialize, job_deserializer=transport.deserialize, max_tries=1, retry_jobs=False,
            ctx={"redis": self.redis, "provider": self.provider, "locks": self.locks},
        )
        self.addAsyncCleanup(self.consumer.close)
        await self.consumer.record_health()

    async def queued(self, call):
        """在消费者启动前检查真实队列中的任务信封与私密请求。"""
        task = asyncio.create_task(call)

        async def stop():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        self.addAsyncCleanup(stop)
        async with asyncio.timeout(6):
            while not (jobs := await self.redis.zrange(self.queue, 0, -1)):
                if task.done():
                    self.fail(f"没有入队 {task.result()}")
                await asyncio.sleep(0.01)
        job_id, = jobs
        command_id = job_id.decode().removeprefix("sandbox:")
        key = transport.request_key(command_id)
        self.addAsyncCleanup(self.redis.delete, key, job_key_prefix + job_id.decode(), result_key_prefix + job_id.decode())
        job = transport.deserialize(await self.redis.get(job_key_prefix + job_id.decode()))
        self.assertEqual((job["f"], job["a"], job["k"]), ("execute_command", [command_id], {}))
        payload = await self.redis.get(key)
        request = transport.sandbox_request.validate_json(transport.codec().decrypt(payload))
        self.assertEqual(request.command_id, command_id)
        for secret in request.environment.values():
            self.assertNotIn(secret.encode(), payload)
        return task, job_id, request

    async def consume(self, call):
        task, job_id, request = await self.queued(call)
        async with asyncio.timeout(25):
            await self.consumer.start_jobs([job_id])
            result = await task
        self.assertFalse(await self.redis.exists(transport.request_key(request.command_id)))
        self.assertEqual(await self.redis.zcard(self.queue), 0)
        return result, request

    async def test_no_service_and_release_notification_routing(self):
        await self.redis.delete(self.health)
        self.assertEqual((await self.backend.aexecute("pwd")).exit_code, 1)
        config.sandbox_provider = "cube"
        await client.enqueue_sandbox_release(self.run_id)
        self.assertEqual(await self.redis.zcard(self.queue), 0)
        config.sandbox_provider = "docker"
        self.assertTrue(await client.enqueue_sandbox_release(self.run_id))
        job_id = f"sandbox-release:{self.run_id}"
        key = job_key_prefix + job_id
        self.addAsyncCleanup(self.redis.delete, key)
        self.assertEqual(await self.redis.zrange(self.queue, 0, -1), [job_id.encode()])
        job = transport.deserialize(await self.redis.get(key))
        self.assertEqual((job["f"], job["a"]), ("release_sandbox", [self.run_id]))
        self.assertTrue(0 < await self.redis.ttl(key) <= transport.QUEUE_SECONDS)

    async def test_run_ownership_lease_and_failed_delivery_prevent_replay(self):
        result, request = await self.consume(self.backend.aexecute("private-command", timeout=500))
        self.assertEqual((request.owner, request.timeout), ("owner", 15))
        self.assertEqual(result.exit_code, 1)
        self.assertNotIn("private-command", result.output)
        replay = await worker.execute_command(
            {**self.consumer.ctx, "job_id": "sandbox:" + request.command_id}, request.command_id,
        )
        self.assertEqual(replay["exit_code"], 1)
        self.assertIn("ValueError", replay["output"])
        self.assertTrue(await service._authorized(request))
        for change in ({"owner": "stale"}, {"uid": "bob"}, {"thread_id": "other"}):
            with self.subTest(change=change):
                self.assertFalse(await service._authorized(request.model_copy(update=change)))
        for slug in ("child", "agent"):
            request.skill_view = True
            request.skill_dir = service.skill_view_path("alice", slug).name
            self.assertEqual(await service._authorized(request), slug == "agent")
        async with self.sessions.begin() as db:
            await AgentRunRepository(db).request_cancel(self.run_id)
        self.assertFalse(await service._authorized(request))
        denied, _ = await self.consume(self.backend.aexecute("pwd"))
        self.assertIn("PermissionError", denied.output)
        self.assertEqual(self.consumer.jobs_retried, 0)

    async def test_docker_caller_cancellation_withdraws_payload_and_marks_reserved_command(self):
        task, _, request = await self.queued(self.backend.aexecute("sleep 10"))
        async with self.sessions.begin() as db:
            await docker_runtime.reserve(db, request, "container", request.timeout)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(await self.redis.exists(transport.request_key(request.command_id)))
        target, = await docker_runtime.pending_stops()
        self.assertEqual((target.run_id, target.command_id), (self.run_id, request.command_id))

    async def wait_for_setup(self, command_id):
        # GETEX 将排队 TTL 改为准备 TTL。此时消费者已读取原始请求，但可能尚未领取。
        key = transport.request_key(command_id)
        async with asyncio.timeout(5):
            while await self.redis.ttl(key) <= transport.QUEUE_SECONDS:
                await asyncio.sleep(0.01)
        return key

    async def test_setup_deadline_includes_user_lock_and_cancellation_withdraws_payload(self):
        config.sandbox_provider = "cube"
        self.addCleanup(setattr, service, "SETUP_SECONDS", service.SETUP_SECONDS)
        lock = self.locks["alice"] = asyncio.Lock()
        async with lock:
            service.SETUP_SECONDS = 0.05
            result, _ = await self.consume(self.backend.aexecute("late"))
            self.assertIn("TimeoutError", result.output)
            service.SETUP_SECONDS = transport.SETUP_SECONDS
            task, job_id, request = await self.queued(self.backend.aexecute("cancelled"))
            await self.consumer.start_jobs([job_id])
            key = await self.wait_for_setup(request.command_id)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertFalse(await self.redis.exists(key))
            async with self.sessions.begin() as db:
                await AgentRunRepository(db).request_cancel(self.run_id)
        await asyncio.wait_for(self.consumer.tasks[job_id.decode()], 5)
        result = transport.deserialize(await self.redis.get(result_key_prefix + job_id.decode()))
        self.assertIn("PermissionError", result["r"]["output"])

    @skipUnless(os.getenv("RUN_DOCKER_SANDBOX_TEST") == "1", "需要 Docker")
    async def test_real_command_masks_environment_limits_output_and_denies_probe_replay(self):
        config.sandbox_docker_socket = os.getenv("SANDBOX_DOCKER_SOCKET", "/var/run/docker.sock")
        provider = DockerProvider()
        self.addAsyncCleanup(provider.shutdown_async)
        self.addAsyncCleanup(provider.release, self.run_id)
        self.consumer.ctx["provider"] = provider
        env = {"MY_SECRET": "offline-probe-value"}
        probe = transport.EnvironmentProbe(kind="environment", command_id=uuid4().hex, uid="alice", environment=env)
        result, _ = await self.consume(client.submit(probe))
        self.assertEqual(result, {"matches": {"MY_SECRET": True}})
        replay = await worker.execute_command(
            {**self.consumer.ctx, "job_id": "sandbox:" + probe.command_id}, probe.command_id,
        )
        self.assertEqual(replay["exit_code"], 1)
        self.addCleanup(transport.run_environment.reset, transport.run_environment.set(("alice", env)))
        result, request = await self.consume(self.backend.aexecute('printf "%s" "$MY_SECRET"; exit 7'))
        self.assertEqual(request.environment, env)
        self.assertEqual((result.exit_code, result.output), (7, "••••"))
        result, _ = await self.consume(self.backend.aexecute("""python3 -c 'print("文" * 50000)'"""))
        self.assertTrue(result.truncated)
        self.assertEqual(result.output, "文" * (transport.MAX_OUTPUT_BYTES // 3))

        # Worker 读取请求后，Docker 启动保护区必须先拿到 Run 行锁。此时替换请求，不能执行任一命令。
        async with self.sessions.begin() as db:
            await db.get(AgentRun, self.run_id, with_for_update=True)
            task, job_id, request = await self.queued(self.backend.aexecute("touch outputs/original"))
            await self.consumer.start_jobs([job_id])
            key = await self.wait_for_setup(request.command_id)
            request.command = "touch outputs/replaced"
            await self.redis.set(key, transport.codec().encrypt(request.model_dump_json().encode()), keepttl=True)
        result = await asyncio.wait_for(task, 15)
        self.assertIn("PermissionError", result.output)
        self.assertFalse(await self.redis.exists(key))
        for name in ("original", "replaced"):
            self.assertFalse((self.root / "workspaces/alice/outputs" / name).exists())
