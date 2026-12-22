"""Agent Run 租约：认领、续租、释放与过期收敛。"""

import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.agents.repositories.agent_run_repository import (
    DEFAULT_RUN_LEASE_SECONDS,
    AgentRunRepository,
)
from backend.database.models import AgentRun, AgentRunExecution, AgentSession, AgentTurn, Message, User


class LeaseTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        AgentRun.metadata.create_all(engine, tables=[
            User.__table__,
            AgentSession.__table__,
            AgentTurn.__table__,
            Message.__table__,
            AgentRun.__table__,
            AgentRunExecution.__table__,
        ])
        self.db = Session(engine, expire_on_commit=False)
        self.addCleanup(self.db.close)
        self.db.execute(User.__table__.insert().values(
            uid="user-1", email="user@example.test", password_hash="unused",
        ))
        self.db.execute(AgentSession.__table__.insert().values(
            id=1, uid="user-1", thread_id="thread-1", agent_id="agent", title="test",
        ))
        self.run = AgentRun(
            id="run-1", uid="user-1", agent_session_id=1,
            thread_id="thread-1", agent_id="agent", agent_status="pending",
        )
        self.db.add(self.run)
        self.db.commit()

        class AsyncSessionAdapter:
            async def execute(_, statement):
                return self.db.execute(statement)

            async def flush(_):
                self.db.flush()

            async def scalar(_, statement):
                return self.db.scalar(statement)

            def add(_, instance):
                self.db.add(instance)

        self.repository = AgentRunRepository(AsyncSessionAdapter())

    def _reload(self) -> AgentRun:
        return self.db.execute(
            select(AgentRun).where(AgentRun.id == "run-1")
        ).scalar_one()

    async def test_claim_writes_a_lease_and_renew_extends_it(self):
        now = datetime.now(UTC)
        claimed = await self.repository.set_running(
            "run-1", worker_id="worker-a:1", lease_seconds=120, now=now,
        )
        self.assertIs(claimed, self.run)
        self.db.commit()
        self.assertEqual(now, self.run.heartbeat_at)
        self.assertEqual(now + timedelta(seconds=120), self.run.lease_expires_at)
        execution = self.db.execute(
            select(AgentRunExecution).where(AgentRunExecution.run_id == "run-1")
        ).scalar_one()
        self.assertEqual("worker-a:1", execution.worker_id)
        self.assertEqual(1, execution.execution_no)
        self.assertEqual("running", execution.status)
        self.assertEqual(now, execution.heartbeat_at.replace(tzinfo=UTC))
        self.assertEqual(now + timedelta(seconds=120), execution.lease_expires_at.replace(tzinfo=UTC))
        self.assertIsNone(execution.finished_at)

        later = now + timedelta(seconds=30)
        renewed = await self.repository.renew_lease(
            "run-1", worker_id="worker-a:1", lease_seconds=120, now=later,
        )
        self.assertTrue(renewed)
        self.db.commit()
        run = self._reload()
        self.assertEqual(later, run.heartbeat_at)
        self.assertEqual(later + timedelta(seconds=120), run.lease_expires_at)
        execution = self.db.execute(
            select(AgentRunExecution).where(AgentRunExecution.run_id == "run-1")
        ).scalar_one()
        self.assertEqual(later, execution.heartbeat_at.replace(tzinfo=UTC))
        self.assertEqual(later + timedelta(seconds=120), execution.lease_expires_at.replace(tzinfo=UTC))

    async def test_other_owner_cannot_renew(self):
        now = datetime.now(UTC)
        await self.repository.set_running("run-1", worker_id="worker-a:1", now=now)
        self.db.commit()

        self.assertFalse(await self.repository.renew_lease(
            "run-1", worker_id="worker-b:1", now=now + timedelta(seconds=5),
        ))

    async def test_expired_lease_cannot_be_renewed(self):
        now = datetime.now(UTC)
        await self.repository.set_running(
            "run-1", worker_id="worker-a:1", lease_seconds=30, now=now,
        )
        self.db.commit()

        self.assertFalse(await self.repository.renew_lease(
            "run-1",
            worker_id="worker-a:1",
            lease_seconds=30,
            now=now + timedelta(seconds=31),
        ))

    async def test_owner_expires_while_blocked_on_row_lock(self):
        start = datetime.now(UTC)
        await self.repository.set_running("run-1", worker_id="owner", lease_seconds=10, now=start)
        self.db.commit()
        original = self.repository._lock_update

        async def acquire_after_expiry(run_id):
            run = await original(run_id)
            clock.now.return_value = start + timedelta(seconds=11)
            return run

        with (
            patch("backend.agents.repositories.agent_run_repository.datetime") as clock,
            patch.object(self.repository, "_lock_update", side_effect=acquire_after_expiry),
        ):
            clock.now.return_value = start + timedelta(seconds=9)
            self.assertFalse(await self.repository.renew_lease("run-1", worker_id="owner"))
            clock.now.return_value = start + timedelta(seconds=9)
            result = await self.repository.set_agent_terminal("run-1", worker_id="owner", status="failed")
            self.assertFalse(result.changed)
            self.assertFalse(await self.repository.release_for_retry("run-1", worker_id="owner"))
        self.assertEqual(self._reload().agent_status, "running")

    async def test_reconcile_fails_expired_runs_and_cancels_cancel_requested(self):
        now = datetime.now(UTC)
        await self.repository.set_running(
            "run-1", worker_id="worker-a:1", lease_seconds=30, now=now,
        )
        self.run.agent_status = "cancel_requested"
        self.db.execute(Message.__table__.insert().values(
            agent_session_id=1,
            agent_run_id="run-1",
            role="assistant",
            content="",
            message_type="model_audit",
            execution_status="running",
        ))
        self.db.commit()

        reconciled, signal_ids = await self.repository.reconcile_expired_leases(
            now=now + timedelta(seconds=31)
        )
        self.db.commit()

        self.assertEqual(["run-1"], [run.id for run in reconciled])
        self.assertEqual([], signal_ids)
        run = self._reload()
        self.assertEqual("cancelled", run.agent_status)
        self.assertIsNone(run.worker_id)
        self.assertIsNone(run.lease_expires_at)
        self.assertIsNone(run.heartbeat_at)
        self.assertIsNotNone(run.finished_at)
        audit = self.db.execute(
            select(Message).where(Message.agent_run_id == "run-1")
        ).scalar_one()
        self.assertEqual("interrupted", audit.execution_status)
        self.assertIsNotNone(audit.finished_at)

    async def test_reconcile_marks_running_as_failed_when_lease_expires(self):
        now = datetime.now(UTC)
        await self.repository.set_running(
            "run-1", worker_id="worker-a:1", lease_seconds=30, now=now,
        )
        self.db.commit()

        await self.repository.reconcile_expired_leases(now=now + timedelta(seconds=31))
        self.db.commit()

        run = self._reload()
        self.assertEqual("failed", run.agent_status)
        self.assertEqual("LeaseExpired", run.error_type)
        self.assertIn("lease expired", run.error.lower())

    async def test_live_lease_is_left_alone(self):
        now = datetime.now(UTC)
        await self.repository.set_running(
            "run-1", worker_id="worker-a:1", lease_seconds=120, now=now,
        )
        self.db.commit()

        reconciled, signal_ids = await self.repository.reconcile_expired_leases(
            now=now + timedelta(seconds=30)
        )

        self.assertEqual([], reconciled)
        self.assertEqual([], signal_ids)
        self.assertEqual("running", self._reload().agent_status)

    async def test_cancel_requested_stops_renewal(self):
        now = datetime.now(UTC)
        await self.repository.set_running(
            "run-1", worker_id="worker-a:1", lease_seconds=120, now=now,
        )
        await self.repository.request_cancel("run-1")
        self.db.commit()

        renewed = await self.repository.renew_lease(
            "run-1",
            worker_id="worker-a:1",
            lease_seconds=120,
            now=now + timedelta(seconds=30),
        )
        self.assertFalse(renewed)
        execution = self.db.execute(
            select(AgentRunExecution).where(AgentRunExecution.run_id == "run-1")
        ).scalar_one()
        self.assertIsNone(execution.finished_at)
        self.assertEqual(
            now + timedelta(seconds=120),
            execution.lease_expires_at.replace(tzinfo=UTC),
        )

        terminal = await self.repository.set_agent_terminal(
            "run-1", worker_id="worker-a:1", status="cancelled",
        )
        self.assertTrue(terminal.changed)
        self.db.commit()
        execution = self.db.execute(
            select(AgentRunExecution).where(AgentRunExecution.run_id == "run-1")
        ).scalar_one()
        self.assertEqual("cancelled", execution.status)

    async def test_check_run_stopped_uses_attempt_owner_and_lease(self):
        now = datetime.now(UTC)
        await self.repository.set_running(
            "run-1", worker_id="worker-a:1", lease_seconds=30, now=now,
        )
        self.db.commit()

        live = await self.repository.check_run_stopped(
            "run-1", worker_id="worker-a:1", now=now + timedelta(seconds=5),
        )
        self.assertFalse(live.stopped)
        self.assertEqual("worker-a:1", self._reload().worker_id)

        other_owner = await self.repository.check_run_stopped(
            "run-1", worker_id="worker-b:1", now=now + timedelta(seconds=5),
        )
        self.assertTrue(other_owner.stopped)
        self.assertEqual("owner_mismatch", other_owner.reason)

        expired = await self.repository.check_run_stopped(
            "run-1", worker_id="worker-a:1", now=now + timedelta(seconds=31),
        )
        self.assertTrue(expired.stopped)
        self.assertEqual("lease_expired", expired.reason)

        await self.repository.request_cancel("run-1")
        self.db.commit()
        cancelled = await self.repository.check_run_stopped(
            "run-1", worker_id="worker-a:1", now=now + timedelta(seconds=5),
        )
        self.assertTrue(cancelled.stopped)
        self.assertEqual("cancel_requested", cancelled.reason)

        terminal = await self.repository.set_agent_terminal(
            "run-1", worker_id="worker-a:1", status="cancelled",
        )
        self.assertTrue(terminal.changed)
        self.db.commit()
        terminal = await self.repository.check_run_stopped(
            "run-1", worker_id="worker-a:1", now=now + timedelta(seconds=5),
        )
        self.assertTrue(terminal.stopped)
        self.assertEqual("terminal", terminal.reason)

    async def test_terminal_status_releases_the_lease(self):
        now = datetime.now(UTC)
        await self.repository.set_running(
            "run-1", worker_id="worker-a:1", lease_seconds=DEFAULT_RUN_LEASE_SECONDS, now=now,
        )
        self.db.commit()

        terminal = await self.repository.set_agent_terminal(
            "run-1", worker_id="worker-a:1", status="completed",
        )
        self.db.commit()

        self.assertTrue(terminal.changed)
        run = self._reload()
        self.assertEqual("completed", run.agent_status)
        self.assertIsNone(run.heartbeat_at)
        self.assertIsNone(run.lease_expires_at)
        execution = self.db.execute(
            select(AgentRunExecution).where(AgentRunExecution.run_id == "run-1")
        ).scalar_one()
        self.assertEqual("completed", execution.status)
        self.assertIsNotNone(execution.finished_at)
        self.assertEqual(([], []), await self.repository.reconcile_expired_leases(
            now=now + timedelta(seconds=3600)
        ))

    async def test_reconcile_converges_unclaimed_cancel_requested_run(self):
        now = datetime.now(UTC)
        await self.repository.request_cancel("run-1")
        self.db.commit()

        reconciled, signal_ids = await self.repository.reconcile_expired_leases(now=now)
        self.db.commit()

        self.assertEqual(["run-1"], [item.id for item in reconciled])
        self.assertEqual([], signal_ids)
        run = self._reload()
        self.assertEqual("cancelled", run.agent_status)
        self.assertIsNotNone(run.finished_at)

    async def test_recover_unclaimed_pending_runs_requeues_or_times_out(self):
        now = datetime.now(UTC)
        self.run.created_at = now - timedelta(seconds=30)
        self.db.commit()

        requeue, timed_out = await self.repository.recover_unclaimed_pending_runs(
            now=now, dispatch_timeout_seconds=900,
        )
        self.assertEqual(["run-1"], [item.id for item in requeue])
        self.assertEqual([], timed_out)
        self.assertEqual("pending", self._reload().agent_status)

        requeue_late, timed_out_late = await self.repository.recover_unclaimed_pending_runs(
            now=now + timedelta(seconds=901), dispatch_timeout_seconds=900,
        )
        self.db.commit()
        self.assertEqual([], requeue_late)
        self.assertEqual(["run-1"], [item.id for item in timed_out_late])
        run = self._reload()
        self.assertEqual("failed", run.agent_status)
        self.assertEqual("DispatchTimeout", run.error_type)

    async def test_reconcile_preserves_live_runs_and_cascades_subagents_after_parent_expires(self):
        now = datetime.now(UTC)
        await self.repository.set_running(
            "run-1", worker_id="worker-a:1", lease_seconds=30, now=now,
        )
        sub_running = AgentRun(
            id="sub-running",
            uid="user-1",
            agent_session_id=1,
            thread_id="thread-sub-1",
            agent_id="search_agent",
            run_type="subagent",
            created_by_run_id="run-1",
            agent_status="pending",
        )
        sub_pending = AgentRun(
            id="sub-pending",
            uid="user-1",
            agent_session_id=1,
            thread_id="thread-sub-2",
            agent_id="search_agent",
            run_type="subagent",
            created_by_run_id="run-1",
            agent_status="pending",
            created_at=now,
        )
        self.db.add_all([sub_running, sub_pending])
        self.db.commit()
        await self.repository.set_running(
            "sub-running", worker_id="worker-a:2", lease_seconds=120, now=now,
        )
        self.db.commit()

        self.assertEqual(
            ([], []),
            await self.repository.reconcile_expired_leases(now=now + timedelta(seconds=5)),
        )

        reconciled, signal_ids = await self.repository.reconcile_expired_leases(
            now=now + timedelta(seconds=31),
        )
        requeue, timed_out = await self.repository.recover_unclaimed_pending_runs(
            now=now + timedelta(seconds=31),
        )
        self.db.commit()

        self.assertEqual(
            {"run-1", "sub-running", "sub-pending"},
            {item.id for item in reconciled},
        )
        self.assertEqual(["sub-running"], signal_ids)
        self.assertEqual([], requeue)
        self.assertEqual([], timed_out)
        self.assertEqual("failed", self._reload().agent_status)
        self.assertEqual(
            "cancel_requested",
            self.db.execute(select(AgentRun).where(AgentRun.id == "sub-running")).scalar_one().agent_status,
        )
        self.assertEqual(
            "cancelled",
            self.db.execute(select(AgentRun).where(AgentRun.id == "sub-pending")).scalar_one().agent_status,
        )

    async def test_parent_terminal_cascades_to_pending_and_running_subagents(self):
        now = datetime.now(UTC)
        await self.repository.set_running(
            "run-1", worker_id="worker-a:1", lease_seconds=120, now=now,
        )
        sub_running = AgentRun(
            id="sub-running",
            uid="user-1",
            agent_session_id=1,
            thread_id="thread-sub-1",
            agent_id="search_agent",
            run_type="subagent",
            created_by_run_id="run-1",
            agent_status="pending",
        )
        sub_pending = AgentRun(
            id="sub-pending",
            uid="user-1",
            agent_session_id=1,
            thread_id="thread-sub-2",
            agent_id="search_agent",
            run_type="subagent",
            created_by_run_id="run-1",
            agent_status="pending",
        )
        self.db.add_all([sub_running, sub_pending])
        self.db.commit()
        await self.repository.set_running(
            "sub-running", worker_id="worker-b:1", lease_seconds=120, now=now,
        )
        self.db.commit()

        terminal = await self.repository.set_agent_terminal(
            "run-1",
            worker_id="worker-a:1",
            status="failed",
            error="boom",
            error_type="RuntimeError",
        )
        self.db.commit()

        self.assertTrue(terminal.changed)
        self.assertEqual(["sub-running"], terminal.cascaded_signal_run_ids)
        self.assertFalse(hasattr(self.repository, "last_cascaded_signal_run_ids"))
        self.assertEqual(
            "cancel_requested",
            self.db.execute(select(AgentRun).where(AgentRun.id == "sub-running")).scalar_one().agent_status,
        )
        self.assertEqual(
            "cancelled",
            self.db.execute(select(AgentRun).where(AgentRun.id == "sub-pending")).scalar_one().agent_status,
        )

    async def test_reconcile_expired_leases_returns_explicit_subagent_signals(self):
        now = datetime.now(UTC)
        expired_parent = AgentRun(
            id="run-expired",
            uid="user-1",
            agent_session_id=1,
            thread_id="thread-expired",
            agent_id="agent",
            agent_status="pending",
        )
        expired_sub = AgentRun(
            id="sub-expired-running",
            uid="user-1",
            agent_session_id=1,
            thread_id="thread-sub-exp",
            agent_id="search_agent",
            run_type="subagent",
            created_by_run_id="run-expired",
            agent_status="pending",
        )
        timeout_parent = AgentRun(
            id="run-timeout",
            uid="user-1",
            agent_session_id=1,
            thread_id="thread-timeout",
            agent_id="agent",
            agent_status="pending",
            created_at=now - timedelta(seconds=901),
        )
        self.run.created_at = now - timedelta(seconds=10)
        self.db.add_all([expired_parent, expired_sub, timeout_parent])
        self.db.commit()
        await self.repository.set_running(
            "run-expired", worker_id="worker-a:1", lease_seconds=30, now=now,
        )
        await self.repository.set_running(
            "sub-expired-running", worker_id="worker-b:1", lease_seconds=120, now=now,
        )
        self.db.commit()

        reconciled, expired_signals = await self.repository.reconcile_expired_leases(
            now=now + timedelta(seconds=31),
        )
        self.assertEqual(
            {"run-expired", "sub-expired-running"},
            {item.id for item in reconciled},
        )
        self.assertEqual(["sub-expired-running"], expired_signals)

        requeue, timed_out = await self.repository.recover_unclaimed_pending_runs(
            now=now + timedelta(seconds=31), dispatch_timeout_seconds=900,
        )
        self.db.commit()
        self.assertEqual(["run-1"], [item.id for item in requeue])
        self.assertEqual(["run-timeout"], [item.id for item in timed_out])

    async def test_reconcile_converges_orphaned_running_without_lease_while_keeping_live_run(self):
        now = datetime.now(UTC)
        await self.repository.set_running(
            "run-1", worker_id="worker-a:1", lease_seconds=120, now=now,
        )
        orphan_running = AgentRun(
            id="run-orphan-no-lease",
            uid="user-1",
            agent_session_id=1,
            thread_id="thread-orphan",
            agent_id="agent",
            agent_status="running",
            worker_id=None,
            lease_expires_at=None,
        )
        pending_run = AgentRun(
            id="run-pending",
            uid="user-1",
            agent_session_id=1,
            thread_id="thread-pending",
            agent_id="agent",
            agent_status="pending",
        )
        self.db.add_all([orphan_running, pending_run])
        self.db.commit()

        reconciled, signal_ids = await self.repository.reconcile_expired_leases(
            now=now + timedelta(seconds=10),
        )
        self.db.commit()

        self.assertEqual(["run-orphan-no-lease"], [item.id for item in reconciled])
        self.assertEqual([], signal_ids)
        self.assertEqual("running", self._reload().agent_status)
        reloaded_orphan = self.db.execute(
            select(AgentRun).where(AgentRun.id == "run-orphan-no-lease")
        ).scalar_one()
        self.assertEqual("failed", reloaded_orphan.agent_status)
        self.assertEqual("LeaseExpired", reloaded_orphan.error_type)
        reloaded_pending = self.db.execute(
            select(AgentRun).where(AgentRun.id == "run-pending")
        ).scalar_one()
        self.assertEqual("pending", reloaded_pending.agent_status)
