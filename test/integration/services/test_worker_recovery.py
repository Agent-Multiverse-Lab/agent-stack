"""用真实 PostgreSQL 验证进程失联、重投和并发取消。外部模型和消息队列由测试替代。"""

import asyncio
import multiprocessing
import os
import signal
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from arq.worker import RetryJob
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.configs import config
from backend.infrastructure.database import postgres_manager
from backend.infrastructure.database.models import (
    AgentEnvironment,
    AgentRun,
    AgentRunExecution,
    AgentSession,
    AgentSessionRelation,
    AgentTurn,
    Message,
    Project,
    User,
)
from backend.services.agent_service.execution import cancellation_cleanup
from backend.services.agent_service.execution.run_creation import RunCreation
from backend.services.agent_service.repositories import AgentRunRepository
from backend.worker import lease
from backend.worker.jobs import agent_run
from test.support.schema import create_test_tables


def _engine(schema):
    return create_async_engine(config.database_url, connect_args={"server_settings": {"search_path": schema}})


@contextmanager
def _worker(sessions):
    message = SimpleNamespace(content="perform action", message_type="text", image_content=None, msg_metadata={})
    with (
        patch.object(postgres_manager, "get_async_session_context", sessions.begin),
        patch.object(config, "sandbox_provider", "cube"),
        patch.object(agent_run, "_get_agent_input_msg", AsyncMock(return_value=message)),
        patch.object(agent_run, "write_stream_event", AsyncMock()),
        patch.object(agent_run, "clear_agent_run_cancel_signal", AsyncMock()),
        patch.object(lease, "enqueue_sandbox_release", AsyncMock()) as cleanup,
        patch.object(lease, "wait_agent_run_cancel_signal", lambda _: asyncio.Event().wait()),
    ):
        yield cleanup


def _run_until_killed(schema, ready):
    async def run():
        engine = _engine(schema)
        sessions = async_sessionmaker(engine, expire_on_commit=False)

        async def stream(**kwargs):
            # 在独立事务里模拟一个已发生的外部副作用，任务本身仍在运行。
            async with sessions.begin() as db:
                await db.execute(text("INSERT INTO effects VALUES (1)"))
            ready.set()
            await asyncio.Event().wait()
            yield b""

        try:
            with _worker(sessions), patch.object(agent_run, "stream_agent_response", stream):
                await agent_run.process_agent_run({"worker_id": "victim"}, "run")
        finally:
            await engine.dispose()

    asyncio.run(run())


@unittest.skipUnless(os.environ.get("RUN_REQUEST_DISPATCH_TEST") == "1", "需要独立的 PostgreSQL 测试库")
class WorkerRecoveryTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.schema = "worker_recovery_" + uuid4().hex
        engine = _engine(self.schema)
        self.addAsyncCleanup(engine.dispose)

        async def drop():
            async with engine.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA IF EXISTS "{self.schema}" CASCADE'))

        self.addAsyncCleanup(drop)
        async with engine.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{self.schema}"'))
            await conn.run_sync(
                create_test_tables, User, AgentEnvironment, Project, AgentSession, AgentSessionRelation, AgentRun,
                AgentRunExecution, AgentTurn, Message,
            )
            await conn.execute(text("CREATE TABLE effects (value integer)"))
        self.sessions = async_sessionmaker(engine, expire_on_commit=False)
        self.cleanup = self.enterContext(_worker(self.sessions))
        async with self.sessions.begin() as db:
            db.add(User(uid="u", email="u@example.test", password_hash="unused"))
            member = AgentSession(uid="u", thread_id="thread", title="root", agent_id="agent")
            db.add(member)
            await db.flush()
            run = await RunCreation(db).start_turn(
                member, agent_slug="agent", run_id="run", request_id="input", trigger_message_id=1,
                run_metadata={"model_spec": "test:model"},
            )
            self.turn_id = run.turn_id

    @unittest.skipUnless(os.name == "posix", "需要 SIGKILL")
    async def test_crash_after_action_waits_for_lease_then_fails_without_replay(self):
        ctx = multiprocessing.get_context("spawn")
        ready = ctx.Event()
        child = ctx.Process(target=_run_until_killed, args=(self.schema, ready))
        child.start()
        try:
            async with asyncio.timeout(90):
                while not ready.is_set():
                    self.assertTrue(child.is_alive(), f"worker exited: {child.exitcode}")
                    await asyncio.sleep(0.1)
        finally:
            if child.is_alive():
                child.kill()
            await asyncio.to_thread(child.join, 10)
        self.assertEqual(child.exitcode, -signal.SIGKILL)
        child.close()

        # 重启当下仍不能夺取有效租约；超过最后一次心跳的租约才可收尾。
        with patch.object(agent_run, "stream_agent_response") as stream:
            self.assertEqual(await lease.reconcile_expired_run_leases(), 0)
            await agent_run.process_agent_run({"worker_id": "replacement"}, "run")
            async with self.sessions.begin() as db:
                run = await db.get(AgentRun, "run")
                self.assertEqual(run.agent_status, "running")
                # 进程已退出，缩短数据库中的最后一次租约，直接运行真实巡检入口。
                execution = (await db.scalars(select(AgentRunExecution))).one()
                run.lease_expires_at = execution.lease_expires_at = run.started_at
            self.assertEqual(await lease.reconcile_expired_run_leases(), 1)
            self.assertEqual(await lease.reconcile_expired_run_leases(), 0)
            self.cleanup.assert_awaited_once_with("run")
            self.assertEqual(await lease.recover_unclaimed_pending_runs(), 0)
            result = await agent_run.process_agent_run({"worker_id": "duplicate"}, "run")
            self.assertEqual(result["status"], "failed")
            stream.assert_not_called()
        async with self.sessions.begin() as db:
            execution = (await db.scalars(select(AgentRunExecution))).one()
            self.assertEqual(execution.status, "lease_expired")
            self.assertEqual((await db.get(AgentTurn, self.turn_id)).status, "failed")
            self.assertEqual(await db.scalar(text("SELECT count(*) FROM effects")), 1)

    async def test_redelivery_with_reset_job_try_still_exhausts_durable_retry_budget(self):
        with patch.object(agent_run, "_get_user", AsyncMock(side_effect=ConnectionError("offline"))):
            for _ in range(lease.WORKER_MAX_TRIES - 1):
                with self.assertRaises(RetryJob):
                    await agent_run.process_agent_run({"job_try": 1}, "run")
                async with self.sessions.begin() as db:
                    current = await db.get(AgentRun, "run")
                    self.assertEqual(current.agent_status, "pending")
                    self.assertIsNone(current.worker_id)
            with self.assertRaises(ConnectionError):
                await agent_run.process_agent_run({"job_try": 1}, "run")
        async with self.sessions.begin() as db:
            attempts = (await db.scalars(select(AgentRunExecution).order_by(AgentRunExecution.execution_no))).all()
            self.assertEqual([a.status for a in attempts], ["retry_released", "retry_released", "failed"])
            self.assertEqual((await db.get(AgentTurn, self.turn_id)).status, "failed")
        self.assertEqual(self.cleanup.await_count, lease.WORKER_MAX_TRIES)

    async def test_durable_cancellation_beats_transient_failure_during_preparation(self):
        async def cancel(**_):
            async with self.sessions.begin() as db:
                await AgentRunRepository(db).request_cancel("run")
            raise ConnectionError("offline")

        with patch.object(agent_run, "_get_user", cancel):
            result = await agent_run.process_agent_run({"job_try": 1}, "run")
        self.assertEqual(result, ("cancelled", True))
        async with self.sessions.begin() as db:
            self.assertEqual((await db.get(AgentRun, "run")).agent_status, "cancelled")
            self.assertEqual((await db.get(AgentTurn, self.turn_id)).status, "cancel_requested")
            self.assertEqual((await db.scalars(select(AgentRunExecution))).one().status, "cancelled")
            self.assertTrue(await AgentRunRepository(db).has_pending_cleanup("thread"))
        with (
            patch.object(cancellation_cleanup, "session_context", self.sessions.begin),
            patch.object(cancellation_cleanup, "_cleanup_graph", AsyncMock()) as cleanup,
        ):
            self.assertEqual(await cancellation_cleanup.reconcile_checkpoints(), 1)
            self.assertEqual(await cancellation_cleanup.reconcile_checkpoints(), 0)
            cleanup.assert_awaited_once()
        async with self.sessions.begin() as db:
            self.assertEqual((await db.get(AgentTurn, self.turn_id)).status, "cancelled")
            self.assertFalse(await AgentRunRepository(db).has_pending_cleanup("thread"))
