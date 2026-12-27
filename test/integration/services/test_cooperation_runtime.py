"""真实 PostgreSQL 验证协作树控制与执行名额的事务边界。"""

import asyncio
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.configs import config
from backend.infrastructure.database.models import (
    Agent,
    AgentRun,
    AgentRunExecution,
    AgentRunRequest,
    AgentSession,
    AgentSessionRelation,
    AgentTurn,
    Message,
    Project,
    User,
)
from backend.sandbox import docker_runtime
from backend.sandbox import service as sandbox_service
from backend.services.agent_service.collaboration import runtime as cooperation_runtime
from backend.services.agent_service.collaboration.recovery import recover_wait
from backend.services.agent_service.collaboration.sessions import session_tree
from backend.services.agent_service.errors import AgentRunConflictError
from backend.services.agent_service.execution import cancellation_cleanup, scheduler
from backend.services.agent_service.execution import request_queue as request_queue_service
from backend.services.agent_service.execution import requests as request_service
from backend.services.agent_service.execution.run_creation import RunCreation
from backend.services.agent_service.models.docker_sandbox import DockerSandbox
from backend.services.agent_service.models.inputs import AgentInputReceipt
from backend.services.agent_service.repositories import AgentMessageRepository, AgentRunRepository
from backend.services.agent_service.repositories.cooperation_runtime import deferred_member
from backend.services.agent_service.repositories.cooperation_settings import save_cooperation_limits
from test.support.schema import create_test_tables


@unittest.skipUnless(os.getenv("RUN_REQUEST_DISPATCH_TEST") == "1", "需要独立的 PostgreSQL 测试库")
class CooperationRuntimeTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        schema = "cooperation_" + uuid4().hex
        engine = create_async_engine(config.database_url, connect_args={"server_settings": {"search_path": schema}})
        self.addAsyncCleanup(engine.dispose)

        async def cleanup():
            async with engine.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))

        self.addAsyncCleanup(cleanup)
        async with engine.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            await conn.run_sync(
                create_test_tables, User, Agent, Project, AgentSession, AgentSessionRelation, AgentRun, AgentRunExecution,
                AgentTurn, AgentRunRequest, Message, AgentInputReceipt, DockerSandbox,
            )
        self.sessions = async_sessionmaker(engine, expire_on_commit=False)
        self.enterContext(patch.object(cancellation_cleanup, "session_context", self.sessions.begin))
        self.enterContext(patch.object(cooperation_runtime, "session_context", self.sessions.begin))
        self.signal = self.enterContext(patch.object(cooperation_runtime, "publish_agent_run_cancel_signal", AsyncMock()))
        self.enqueue = self.enterContext(patch.object(scheduler, "enqueue_agent_run", AsyncMock()))
        self.enterContext(patch.object(scheduler, "get_enabled_model", AsyncMock()))
        self.enterContext(patch.object(scheduler, "session_context", self.sessions.begin))
        self.enterContext(patch.object(request_service, "enqueue_agent_run", self.enqueue))
        self.model = self.enterContext(patch.object(
            request_service, "get_enabled_model", AsyncMock(return_value=SimpleNamespace(model_ref="test:model")),
        ))
        async with self.sessions.begin() as db:
            self.user = User(uid="u", email="u@example.org", password_hash="unused")
            db.add(self.user)
            db.add(Agent(slug="agent", backend_id="LeaderAgent", name="协作", internal_only=False))
            self.root = await self.create_member(db, "main", "main")
            self.left = await self.create_member(db, "left", "main")
            self.right = await self.create_member(db, "right", "main")
            self.other = await self.create_member(db, "other", "other")

    async def create_member(self, db, name, root):
        member = AgentSession(
            uid="u", thread_id=name, tree_root_thread_id=root, title=name, agent_id="agent",
            cooperation_path="/root" if name == root else f"/root/{name}",
        )
        db.add(member)
        await db.flush()
        if name != root:
            db.add(AgentSessionRelation(
                uid="u", parent_agent_session_id=self.root.agent_session_id,
                child_agent_session_id=member.id, created_by_run_id=self.root.id,
            ))
            await db.flush()
        return await RunCreation(db).start_turn(
            member, agent_slug="agent", run_id=name, request_id=f"input-{name}", trigger_message_id=1,
            run_metadata={"model_spec": "test:model"},
        )

    async def control(self, key, stopped, *, uid="u", target="main"):
        async with self.sessions() as db:
            return await cooperation_runtime.control_tree(
                db, uid=uid, thread_id=target, stopped=stopped, idempotency_key=key,
            )

    async def claim(self, run_id):
        async with self.sessions.begin() as db:
            return await AgentRunRepository(db).set_running(run_id, worker_id="worker-" + run_id)

    async def submit(self, target, key, **options):
        async with self.sessions() as db:
            return await request_service.submit_agent_run_request(
                db=db, current_user=self.user,
                request_input=request_service.SubmitAgentRunRequestInput(
                    thread_id=target, agent_id="agent", query=key, idempotency_key=key, **options,
                ),
            )

    async def test_audit_waits_for_session_before_locking_sender_run(self):
        """协作锁住会话后，审计写入不能先占用它接下来要锁的 Run。"""
        await self.claim("main")
        pid = asyncio.get_running_loop().create_future()

        async def record_tool():
            async with self.sessions.begin() as audit:
                pid.set_result(await audit.scalar(text("SELECT pg_backend_pid()")))
                run = await AgentRunRepository(audit).lock_output_persistence(
                    "main", uid="u", worker_id="worker-main", agent_session_thread_id="main", request_id="input-main",
                )
                audit.add(Message(agent_session_id=run.agent_session_id, agent_run_id=run.id,
                                  role="tool", message_type="tool_audit", content=""))
                await audit.flush()

        async with asyncio.timeout(8):
            async with self.sessions.begin() as sender:
                await sender.get(AgentSession, self.root.agent_session_id, with_for_update=True)
                task = asyncio.create_task(record_tool())
                try:
                    audit_pid = await pid
                    while not await sender.scalar(text(
                        "SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))"
                    ).bindparams(pid=audit_pid)):
                        if task.done():
                            await task
                            self.fail("审计事务未等待主会话")
                        await asyncio.sleep(0.01)
                    await sender.get(AgentRun, "main", with_for_update={"nowait": True})
                except BaseException:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    raise
            await task

    async def test_existing_stopped_tree_preserves_sibling_queue_across_upgrade(self):
        from importlib import import_module

        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        migration = import_module("migrate.versions.0053_cooperation_queue_pause")

        def upgrade(conn):
            with Operations.context(MigrationContext.configure(conn)):
                migration.downgrade()
                migration.upgrade()

        right = await self.submit("right", "held")
        await self.control("stop", True)
        async with self.sessions.begin() as db:
            await (await db.connection()).run_sync(upgrade)
        await self.submit("left", "restart")
        self.assertEqual(await scheduler.recover_ready_queued_requests(), [])
        async with self.sessions() as db:
            self.assertTrue((await db.get(AgentSession, self.right.agent_session_id)).queue_paused)
            self.assertEqual((await db.get(AgentRunRequest, right.request_id)).status, "queued")

    async def test_user_input_restarts_only_its_fifo_until_continue_all(self):
        left = await self.submit("left", "old-left")
        right = await self.submit("right", "old-right")
        async with self.sessions.begin() as db:
            # 普通失败允许委派继续派发，但整树暂停必须阻止同样的后台自动派发。
            head = await db.get(AgentRunRequest, right.request_id)
            head.agent_request_config = {**head.agent_request_config, "delegated_by": "main", "sender": "main"}
        await self.control("stop", True)
        self.assertEqual((await self.submit("right", "old-right")).request_id, right.request_id)
        async with self.sessions() as db:
            self.assertTrue((await db.get(AgentSession, self.root.agent_session_id)).cooperation_stopped)
        first, replay = await asyncio.wait_for(asyncio.gather(
            self.submit("left", "new"), self.submit("left", "new"),
        ), timeout=10)
        self.assertEqual(first.request_id, replay.request_id)
        self.assertEqual(first.status, "queued")
        self.assertEqual(await scheduler.recover_ready_queued_requests(), [])
        async with self.sessions() as db:
            root = await db.get(AgentSession, self.root.agent_session_id)
            self.assertFalse(root.cooperation_stopped)
            sessions = {item["thread_id"]: item for item in await session_tree(db, root)}
            self.assertTrue(sessions["right"]["queue_paused"])
            self.assertFalse(sessions["left"]["queue_paused"])
            queue = await request_queue_service.get_thread_queue_snapshot(db=db, uid="u", thread_id="right")
            self.assertEqual(queue.queue.status, "paused")
            self.assertTrue(queue.queue.can_continue)
            self.assertEqual((await db.get(AgentRunRequest, right.request_id)).status, "queued")
            self.assertEqual((await db.get(AgentRunRequest, first.request_id)).status, "queued")
            left_run_id = (await db.get(AgentRunRequest, left.request_id)).dispatched_run_id
            self.assertTrue(left_run_id)
            self.enqueue.assert_awaited_once_with(left_run_id)
        await self.control("resume-remaining", False)
        await self.control("resume-remaining", False)
        async with self.sessions() as db:
            right_run_id = (await db.get(AgentRunRequest, right.request_id)).dispatched_run_id
            self.assertTrue(right_run_id)
            self.assertFalse((await db.get(AgentSession, self.right.agent_session_id)).queue_paused)
            self.assertEqual(self.enqueue.await_count, 2)
            self.enqueue.assert_awaited_with(right_run_id)

    async def test_only_new_accepted_user_input_can_restart_a_drained_tree(self):
        await self.submit("left", "prior")
        await self.control("stop", True)
        with self.assertRaises(AgentRunConflictError):
            await self.submit("main", "scheduled", origin="schedule")
        self.assertEqual((await self.submit("left", "reject", dispatch_policy="reject")).status, "rejected")
        async with self.sessions.begin() as db:
            (await db.get(AgentRun, "right")).runtime_cleanup_pending = True
        with self.assertRaises(AgentRunConflictError):
            await self.submit("main", "restart")
        async with self.sessions.begin() as db:
            self.assertTrue((await db.get(AgentSession, self.root.agent_session_id)).cooperation_stopped)
            (await db.get(AgentRun, "right")).runtime_cleanup_pending = False
        self.model.side_effect = ValueError("无效模型")
        with self.assertRaisesRegex(ValueError, "无效模型"):
            await self.submit("main", "restart")
        self.model.side_effect = None
        async with self.sessions() as db:
            self.assertTrue((await db.get(AgentSession, self.root.agent_session_id)).cooperation_stopped)
        self.enqueue.assert_not_awaited()
        run = await self.submit("main", "restart")
        self.assertEqual(run.agent_status, "pending")
        self.enqueue.assert_awaited_once_with(run.id)
        await self.control("stop-again", True)
        self.assertEqual((await self.submit("main", "restart")).id, run.id)
        async with self.sessions() as db:
            self.assertTrue((await db.get(AgentSession, self.root.agent_session_id)).cooperation_stopped)

    async def test_explicit_single_queue_continue_and_cancelling_last_frozen_input(self):
        left = await self.submit("left", "old-left")
        right = await self.submit("right", "old-right")
        await self.control("stop", True)
        async with self.sessions() as db:
            started = await request_queue_service.continue_thread_queue(
                db=db, current_user=self.user, thread_id="right", idempotency_key="only-right",
            )
            self.assertEqual(started.request_id, right.request_id)
            await request_queue_service.cancel_queued_request(
                db=db, current_user=self.user, request_id=left.request_id, idempotency_key="cancel-left",
            )
            self.assertFalse((await db.get(AgentSession, self.left.agent_session_id)).queue_paused)
        self.enqueue.assert_awaited_once_with(started.id)

    async def test_continue_all_leaves_ordinary_cancellation_paused(self):
        queued = await self.submit("left", "old-left")
        async with self.sessions.begin() as db:
            await AgentRunRepository(db).request_cancel("left")
        await self.control("continue", False)
        async with self.sessions() as db:
            self.assertEqual((await db.get(AgentRunRequest, queued.request_id)).status, "queued")
        self.enqueue.assert_not_awaited()

    async def test_detached_session_cannot_control_or_be_stopped_with_former_tree(self):
        async with self.sessions.begin() as db:
            relation = await db.scalar(select(AgentSessionRelation).where(
                AgentSessionRelation.child_agent_session_id == self.left.agent_session_id,
            ))
            relation.deleted_at = func.now()
        with self.assertRaises(LookupError):
            await self.control("detached", True, target="left")
        await self.control("stop-right", True, target="right")
        async with self.sessions() as db:
            self.assertEqual((await db.get(AgentRun, "left")).agent_status, "pending")

    async def test_committed_limit_changes_affect_next_claim_without_revoking_workers(self):
        async def set_limit(value):
            async with self.sessions.begin() as db:
                await save_cooperation_limits(db, max_cooperation_depth=2, max_cooperation_concurrency=value)

        await set_limit(1)
        self.assertIsNotNone(await self.claim("left"))
        self.assertIsNone(await self.claim("right"))
        await set_limit(2)
        self.assertIsNotNone(await self.claim("right"))
        await set_limit(1)
        self.assertIsNone(await self.claim("main"))
        self.assertIsNotNone(await self.claim("other"))
        async with self.sessions() as db:
            for run_id in ("left", "right"):
                run = await db.get(AgentRun, run_id)
                self.assertEqual((run.agent_status, run.worker_id), ("running", "worker-" + run_id))

    async def test_atomic_claim_limits_siblings_but_not_independent_trees(self):
        self.enterContext(patch.object(config, "max_cooperation_concurrency", 1))
        first, second, other = await asyncio.gather(self.claim("left"), self.claim("right"), self.claim("other"))
        self.assertEqual(sum(item is not None for item in (first, second)), 1)
        self.assertEqual(other.agent_status, "running")
        claimed = first or second
        async with self.sessions.begin() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(AgentRunExecution)), 2)
            pending = await deferred_member(db, claimed.id)
            self.assertEqual(pending.id, "right" if first else "left")
            self.assertIsNone(pending.worker_id)
            await AgentRunRepository(db).suspend_for_turns(
                claimed.id, claimed.worker_id, [{"id": "wait", "mode": "all", "turn_ids": [pending.turn_id]}],
            )
        next_run = await self.claim(pending.id)
        self.assertEqual(next_run.agent_status, "running")
        self.assertNotIn("cooperation_deferred_at", next_run.run_metadata)

    async def test_tree_stop_cleans_docker_members_and_waits_for_failed_release_without_touching_peer_tree(self):
        self.enterContext(patch.object(config, "sandbox_provider", "docker"))
        self.enterContext(patch.object(docker_runtime, "get_session_maker", return_value=self.sessions))
        self.enterContext(patch.object(sandbox_service, "get_session_maker", return_value=self.sessions))
        provider = SimpleNamespace(release=AsyncMock())
        for name in ("main", "left", "other"):
            run = await self.claim(name)
            async with self.sessions.begin() as db:
                db.add(DockerSandbox(run_id=name, container_id="container-" + name, owner=run.worker_id))

        await self.control("stop-from-child", True, target="left")
        self.assertEqual(set(await docker_runtime.due_ids()), {"main", "left"})
        async with self.sessions.begin() as db:
            for name in ("main", "left"):
                await AgentRunRepository(db).set_agent_terminal(name, worker_id="worker-" + name, status="cancelled")

        async def remove(run_id, **kwargs):
            if run_id == "left":
                raise OSError("Docker temporarily unavailable")

        provider.release.side_effect = remove
        with self.assertLogs(sandbox_service.logger, level="ERROR"):
            await sandbox_service.release_candidates(provider, await docker_runtime.due_ids())
        with self.assertRaises(AgentRunConflictError):
            await self.control("blocked", False)
        self.assertEqual(await docker_runtime.due_ids(), ["left"])
        # 独立的图存储不在该数据库夹具中。检查点只允许在各自容器移除后清理。
        with patch.object(cancellation_cleanup, "_cleanup_graph", AsyncMock()) as clean:
            self.assertEqual(await cancellation_cleanup.reconcile_checkpoints(), 1)
            self.assertEqual(clean.await_args.args[2].id, "main")
            with self.assertRaises(AgentRunConflictError):
                await self.control("still-blocked", False)
            provider.release.side_effect = None
            await sandbox_service.release_candidates(provider, await docker_runtime.due_ids())
            self.assertEqual(await cancellation_cleanup.reconcile_checkpoints(), 1)
            self.assertEqual(clean.await_args.args[2].id, "left")
        await self.control("continue", False)
        self.assertEqual({call.args[0] for call in provider.release.await_args_list}, {"main", "left"})
        async with self.sessions() as db:
            self.assertEqual((await db.get(AgentRun, "other")).agent_status, "running")
            self.assertEqual((await db.get(DockerSandbox, "other")).container_id, "container-other")
            self.assertIsNone(await db.get(DockerSandbox, "left"))

    async def test_stop_cancels_open_turns_only_and_continue_dispatches_preserved_input_once(self):
        await self.claim("main")
        await self.claim("left")
        async with self.sessions.begin() as db:
            await AgentRunRepository(db).suspend_for_turns(
                "main", "worker-main", [{"id": "wait", "mode": "all", "turn_ids": [self.left.turn_id]}],
            )
            message = await AgentMessageRepository(db).create_agent_input_message(
                agent_session_id=self.right.agent_session_id, content="later", request_id="later",
            )
            message.status = "queued"
            db.add(AgentRunRequest(
                request_id="later", uid="u", thread_id="right", agent_id="agent", status="queued", queue_seq=1,
                trigger_message_id=message.id, agent_request_config={"model_spec": "test:model"},
            ))
        with self.assertRaises(LookupError):
            await self.control("deny", True, uid="someone-else")
        original = await self.control("stop", True, target="left")
        self.assertEqual(original, {"root_thread_id": "main", "stopped": True})
        self.signal.assert_awaited_once_with("left")
        with self.assertRaises(AgentRunConflictError):
            await self.control("stop", False, target="left")
        with self.assertRaises(AgentRunConflictError):
            await self.control("continue", False)
        async with self.sessions.begin() as db:
            self.assertEqual((await db.get(AgentTurn, self.root.turn_id)).status, "cancel_requested")
            self.assertEqual((await db.get(AgentTurn, self.left.turn_id)).status, "cancel_requested")
            self.assertEqual((await db.get(AgentTurn, self.right.turn_id)).status, "cancelled")
            self.assertEqual((await db.get(AgentRun, "other")).agent_status, "pending")
            right = await db.get(AgentSession, self.right.agent_session_id)
            with self.assertRaises(AgentRunConflictError):
                await cooperation_runtime.require_tree_running(db, right)
            self.assertEqual(
                await scheduler.dispatch_head_in_transaction(db=db, agent_session=right, allow_paused=True),
                (None, None),
            )
            self.assertEqual((await db.get(AgentRunRequest, "later")).status, "queued")
            await AgentRunRepository(db).set_agent_terminal("left", worker_id="worker-left", status="cancelled")
        with patch.object(cancellation_cleanup, "_cleanup_graph", side_effect=OSError("checkpoint offline")):
            with self.assertRaises(RuntimeError):
                await cancellation_cleanup.reconcile_checkpoints()
        with self.assertRaises(AgentRunConflictError):
            await self.control("continue", False)
        with patch.object(cancellation_cleanup, "_cleanup_graph", AsyncMock()) as cleanup:
            winners = await asyncio.gather(*(cancellation_cleanup.reconcile_checkpoints() for _ in range(2)))
            self.assertEqual(sum(winners), 2)
            self.assertCountEqual([call.args[2].id for call in cleanup.await_args_list], ["main", "left"])
        async with self.sessions.begin() as db:
            root_turn = await db.get(AgentTurn, self.root.turn_id)
            self.assertEqual(root_turn.status, "cancelled")
            self.assertIsNone(root_turn.waitpoint)
        self.assertFalse((await self.control("continue", False))["stopped"])
        self.assertEqual(await self.control("stop", True, target="left"), original)
        async with self.sessions() as db:
            self.assertFalse((await db.get(AgentSession, self.root.agent_session_id)).cooperation_stopped)
            request = await db.get(AgentRunRequest, "later")
            self.assertEqual(request.status, "dispatched")
            self.assertNotEqual(request.dispatched_run_id, "right")
            self.enqueue.assert_awaited_once_with(request.dispatched_run_id)
            self.assertEqual((await db.get(AgentTurn, self.right.turn_id)).status, "cancelled")
            self.assertEqual(await db.scalar(select(func.count()).select_from(AgentInputReceipt)), 2)
        await self.control("again", True)
        await self.control("continue", False)
        async with self.sessions() as db:
            self.assertTrue((await db.get(AgentSession, self.root.agent_session_id)).cooperation_stopped)

    async def test_cancel_before_resume_claim_cleans_consumed_waitpoint(self):
        await self.claim("main")
        async with self.sessions.begin() as db:
            runs = AgentRunRepository(db)
            await runs.suspend_for_turns(
                "main", "worker-main", [{"id": "wait", "mode": "all", "turn_ids": [self.left.turn_id]}],
            )
            await runs.request_cancel("left")
            successor = await recover_wait(db, self.root.turn_id)
            self.assertEqual(successor.agent_status, "pending")
            turn = await db.get(AgentTurn, self.root.turn_id)
            self.assertIsNone(turn.waitpoint)
            await runs.request_cancel(successor.id)
            self.assertTrue(await runs.has_pending_cleanup("main"))
            self.assertEqual(turn.status, "cancel_requested")
        with patch.object(cancellation_cleanup, "_cleanup_graph", AsyncMock()) as cleanup:
            self.assertEqual(await cancellation_cleanup.reconcile_checkpoints(), 1)
            self.assertEqual(cleanup.await_args.args[2].id, successor.id)
            self.assertEqual(await cancellation_cleanup.reconcile_checkpoints(), 0)
        async with self.sessions() as db:
            self.assertFalse(await AgentRunRepository(db).has_pending_cleanup("main"))
            self.assertEqual((await db.get(AgentTurn, self.root.turn_id)).status, "cancelled")

    async def test_checkpoint_failure_does_not_change_the_original_error(self):
        await self.claim("main")
        async with self.sessions.begin() as db:
            await AgentRunRepository(db).set_agent_terminal(
                "main", worker_id="worker-main", status="failed", error_type="ExecutionTimeout", error="timeout",
            )
        with patch.object(cancellation_cleanup, "_cleanup_graph", side_effect=OSError("checkpoint offline")):
            with self.assertRaises(RuntimeError):
                await cancellation_cleanup.reconcile_checkpoints()
        async with self.sessions() as db:
            self.assertTrue(await AgentRunRepository(db).has_pending_cleanup("main"))
            self.assertEqual((await db.get(AgentTurn, self.root.turn_id)).status, "failed")
        with patch.object(cancellation_cleanup, "_cleanup_graph", AsyncMock()):
            self.assertEqual(await cancellation_cleanup.reconcile_checkpoints(), 1)
        async with self.sessions() as db:
            run = await db.get(AgentRun, "main")
            self.assertEqual((run.agent_status, run.error_type, run.error), ("failed", "ExecutionTimeout", "timeout"))
            self.assertFalse(await AgentRunRepository(db).has_pending_cleanup("main"))

    async def test_reboot_finishes_a_stopped_tree_and_does_not_apply_a_stale_stop(self):
        async with self.sessions.begin() as db:
            root = await db.get(AgentSession, self.root.agent_session_id)
            root.cooperation_stopped = True
        self.assertEqual(await cooperation_runtime.reconcile_stopped_trees(), 1)
        self.assertEqual(await cooperation_runtime.reconcile_stopped_trees(), 0)
        async with self.sessions.begin() as db:
            self.assertEqual((await db.get(AgentRun, "left")).agent_status, "cancelled")
            self.assertEqual((await db.get(AgentRun, "other")).agent_status, "pending")
            # 模拟沙箱尚未确认清理。
            (await db.get(AgentRun, "left")).runtime_cleanup_pending = True
        with self.assertRaises(AgentRunConflictError):
            await self.control("continue", False)
        async with self.sessions.begin() as db:
            (await db.get(AgentRun, "left")).runtime_cleanup_pending = False
        await self.control("continue", False)
        async with self.sessions.begin() as db:
            await self.create_member(db, "new", "main")
        with patch.object(cooperation_runtime, "stopped_roots", AsyncMock(return_value=[("u", "main")])):
            await cooperation_runtime.reconcile_stopped_trees()
        async with self.sessions() as db:
            self.assertEqual((await db.get(AgentRun, "new")).agent_status, "pending")

    async def test_stop_covers_child_committed_while_waiting_for_parent_lock(self):
        async with self.sessions.begin() as db:
            await db.scalar(select(AgentSession).where(AgentSession.thread_id == "left").with_for_update())
            child = await self.create_member(db, "new", "main")
            stop = asyncio.create_task(self.control("stop", True))
            await asyncio.sleep(0.1)
            self.assertFalse(stop.done())
        await asyncio.wait_for(stop, 10)
        async with self.sessions() as db:
            self.assertEqual((await db.get(AgentTurn, child.turn_id)).status, "cancelled")
        self.assertIsNone(await self.claim("new"))
