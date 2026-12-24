"""真实 PostgreSQL 验证协作树控制与执行名额的事务边界。"""

import asyncio
import os
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.agents.models.inputs import AgentInputReceipt
from backend.agents.repositories import AgentMessageRepository, AgentRunRepository
from backend.agents.repositories.cooperation_runtime import deferred_member
from backend.agents.services import cancellation_cleanup, cooperation_runtime, scheduler
from backend.agents.services.cooperation_recovery import recover_wait
from backend.agents.services.run_creation import RunCreation
from backend.configs import config
from backend.database.models import (
    AgentRun,
    AgentRunExecution,
    AgentRunRequest,
    AgentSession,
    AgentTurn,
    Message,
    Project,
    User,
)
from backend.exception import AgentRunConflictError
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
                create_test_tables, User, Project, AgentSession, AgentRun, AgentRunExecution,
                AgentTurn, AgentRunRequest, Message, AgentInputReceipt,
            )
        self.sessions = async_sessionmaker(engine, expire_on_commit=False)
        self.enterContext(patch.object(cancellation_cleanup, "session_context", self.sessions.begin))
        self.enterContext(patch.object(cooperation_runtime, "session_context", self.sessions.begin))
        self.signal = self.enterContext(patch.object(cooperation_runtime, "publish_agent_run_cancel_signal", AsyncMock()))
        self.enqueue = self.enterContext(patch.object(scheduler, "enqueue_agent_run", AsyncMock()))
        self.enterContext(patch.object(scheduler, "get_enabled_model", AsyncMock()))
        async with self.sessions.begin() as db:
            db.add(User(uid="u", email="u@example.org", password_hash="unused"))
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
