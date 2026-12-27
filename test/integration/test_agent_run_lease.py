"""Agent Run 租约：认领、续租、释放与过期收敛。"""

import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.configs import config
from backend.infrastructure.database.models import AgentRun, AgentRunExecution, AgentSession, AgentTurn, CooperationSettings, Message, User
from backend.services.agent_service.repositories.agent_run_repository import (
    DEFAULT_RUN_LEASE_SECONDS,
    AgentRunRepository,
)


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
            CooperationSettings.__table__,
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
            patch("backend.services.agent_service.repositories.agent_run_repository.datetime") as clock,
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

        reconciled = await self.repository.reconcile_expired_leases(
            now=now + timedelta(seconds=31)
        )
        self.db.commit()

        self.assertEqual(["run-1"], [run.id for run in reconciled])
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

        reconciled = await self.repository.reconcile_expired_leases(
            now=now + timedelta(seconds=30)
        )

        self.assertEqual([], reconciled)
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
        self.assertIsNone(run.worker_id)
        self.assertIsNone(run.heartbeat_at)
        self.assertIsNone(run.lease_expires_at)
        execution = self.db.execute(
            select(AgentRunExecution).where(AgentRunExecution.run_id == "run-1")
        ).scalar_one()
        self.assertEqual("completed", execution.status)
        self.assertIsNotNone(execution.finished_at)
        self.assertEqual([], await self.repository.reconcile_expired_leases(
            now=now + timedelta(seconds=3600)
        ))

    async def test_reconcile_converges_unclaimed_cancel_requested_run(self):
        now = datetime.now(UTC)
        # 兼容升级前已请求取消、仍待巡检的历史记录。
        self.run.agent_status = "cancel_requested"
        self.db.commit()

        reconciled = await self.repository.reconcile_expired_leases(now=now)
        self.db.commit()

        self.assertEqual(["run-1"], [item.id for item in reconciled])
        run = self._reload()
        self.assertEqual("cancelled", run.agent_status)
        self.assertIsNotNone(run.finished_at)

    async def test_late_pending_delivery_cannot_supersede_a_live_execution(self):
        now = datetime.now(UTC)
        await self.repository.set_running("run-1", worker_id="worker", lease_seconds=10, now=now)
        # 模拟只有聚合行丢失归属，执行记录和实际外部副作用仍存在。
        self.run.agent_status, self.run.worker_id = "pending", None
        self.db.commit()
        self.assertEqual([], await self.repository.recover_unclaimed_pending_runs())
        self.assertIsNone(await self.repository.set_running("run-1", worker_id="new"))
        self.assertEqual("worker", self.db.query(AgentRunExecution).one().worker_id)
        await self.repository.reconcile_expired_leases(now=now + timedelta(seconds=11))
        self.assertEqual(self.run.agent_status, "failed")

    async def test_retry_closes_the_previous_attempt_audit(self):
        await self.repository.set_running("run-1", worker_id="worker")
        self.db.execute(Message.__table__.insert().values(
            agent_session_id=1, agent_run_id="run-1", role="assistant", content="",
            message_type="model_audit", execution_status="running",
        ))
        with patch.object(config, "sandbox_provider", "cube"):
            self.assertTrue(await self.repository.release_for_retry("run-1", worker_id="worker"))
        self.assertFalse(await self.repository.has_pending_cleanup("thread-1"))
        self.assertEqual(self.db.query(Message).one().execution_status, "abandoned")
        self.assertEqual(self.db.query(AgentRunExecution).one().status, "retry_released")
        self.assertEqual([self.run], await self.repository.recover_unclaimed_pending_runs())

    async def test_unclaimed_pending_preserves_identity_across_a_long_outage(self):
        self.run.created_at = datetime.now(UTC) - timedelta(days=10)
        self.db.commit()
        for _ in range(2):
            self.assertEqual([self.run], await self.repository.recover_unclaimed_pending_runs())
            self.assertEqual("pending", self._reload().agent_status)
            self.assertIsNone(self.run.error_type)
        self.assertEqual([], self.db.query(AgentRunExecution).all())

    async def test_recovery_excludes_deleted_stopped_and_superseded_work(self):
        member = self.db.get(AgentSession, 1)
        member.deleted_at = datetime.now(UTC)
        self.assertEqual([], await self.repository.recover_unclaimed_pending_runs())
        member.deleted_at = None
        member.cooperation_stopped = True
        self.assertEqual([], await self.repository.recover_unclaimed_pending_runs())
        member.cooperation_stopped = False
        self.run.turn_id = "turn"
        turn = AgentTurn(id="turn", agent_session_id=1, current_run_id="newer")
        self.db.add(turn)
        self.assertEqual([], await self.repository.recover_unclaimed_pending_runs())
        self.assertIsNone(await self.repository.set_running(self.run.id, worker_id="stale"))
        turn.current_run_id = self.run.id
        self.assertEqual([self.run], await self.repository.recover_unclaimed_pending_runs())

    async def test_expired_docker_execution_requires_cleanup_while_new_input_waits(self):
        now = datetime.now(UTC)
        with patch.object(config, "sandbox_provider", "docker"):
            await self.repository.set_running("run-1", worker_id="dead", lease_seconds=1, now=now)
            await self.repository.reconcile_expired_leases(now=now + timedelta(seconds=5))
        self.assertTrue(self.run.runtime_cleanup_pending)
        self.assertEqual("failed", self.run.agent_status)
        next_run = AgentRun(
            id="new", uid="user-1", agent_session_id=1, thread_id="thread-1", agent_id="agent",
        )
        self.db.add(next_run)
        self.db.commit()
        self.assertEqual(["run-1"], await self.repository.runtime_cleanup_ids())
        self.assertEqual([], await self.repository.recover_unclaimed_pending_runs())
        self.assertIsNone(await self.repository.set_running("new", worker_id="next"))
        self.run.runtime_cleanup_pending = False
        self.assertIs(next_run, await self.repository.set_running("new", worker_id="next"))

    async def test_cancelled_run_blocks_recovery_until_its_turn_closes(self):
        self.run.agent_status = "cancelled"
        self.run.turn_id = "turn"
        turn = AgentTurn(id="turn", agent_session_id=1, current_run_id="run-1", status="cancel_requested")
        self.db.add(turn)
        self.db.commit()
        self.assertTrue(await self.repository.has_pending_cleanup("thread-1"))
        self.assertEqual([], await self.repository.runtime_cleanup_ids())
        turn.status, turn.finished_at = "cancelled", datetime.now(UTC)
        self.db.flush()
        self.assertFalse(await self.repository.has_pending_cleanup("thread-1"))

    async def test_reconcile_preserves_subagents_after_parent_expires(self):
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
        sub_running.agent_session_id, sub_pending.agent_session_id = 2, 3
        self.db.add_all([
            AgentSession(id=n, uid="user-1", thread_id=item.thread_id, agent_id="search_agent", title=item.id)
            for n, item in ((2, sub_running), (3, sub_pending))
        ])
        self.db.add_all([sub_running, sub_pending])
        self.db.commit()
        await self.repository.set_running(
            "sub-running", worker_id="worker-a:2", lease_seconds=120, now=now,
        )
        self.db.commit()

        self.assertEqual(
            [],
            await self.repository.reconcile_expired_leases(now=now + timedelta(seconds=5)),
        )

        reconciled = await self.repository.reconcile_expired_leases(
            now=now + timedelta(seconds=31),
        )
        requeue = await self.repository.recover_unclaimed_pending_runs()
        self.db.commit()

        self.assertEqual(
            {"run-1"},
            {item.id for item in reconciled},
        )
        self.assertEqual(["sub-pending"], [run.id for run in requeue])
        self.assertEqual("failed", self._reload().agent_status)
        self.assertEqual(
            "running",
            self.db.execute(select(AgentRun).where(AgentRun.id == "sub-running")).scalar_one().agent_status,
        )
        self.assertEqual(
            "pending",
            self.db.execute(select(AgentRun).where(AgentRun.id == "sub-pending")).scalar_one().agent_status,
        )

    async def test_parent_terminal_preserves_pending_and_running_subagents(self):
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
        self.assertEqual(
            "running",
            self.db.execute(select(AgentRun).where(AgentRun.id == "sub-running")).scalar_one().agent_status,
        )
        self.assertEqual(
            "pending",
            self.db.execute(select(AgentRun).where(AgentRun.id == "sub-pending")).scalar_one().agent_status,
        )

    async def test_reconcile_expired_leases_does_not_interrupt_owned_subagent(self):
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
        timeout_parent.agent_session_id = 2
        self.db.add(AgentSession(id=2, uid="user-1", thread_id="thread-timeout", agent_id="agent", title="long pause"))
        self.db.add_all([expired_parent, expired_sub, timeout_parent])
        self.db.commit()
        await self.repository.set_running(
            "run-expired", worker_id="worker-a:1", lease_seconds=30, now=now,
        )
        await self.repository.set_running(
            "sub-expired-running", worker_id="worker-b:1", lease_seconds=120, now=now,
        )
        self.db.commit()

        reconciled = await self.repository.reconcile_expired_leases(
            now=now + timedelta(seconds=31),
        )
        self.assertEqual(
            {"run-expired"},
            {item.id for item in reconciled},
        )
        self.assertEqual("running", expired_sub.agent_status)

        requeue = await self.repository.recover_unclaimed_pending_runs()
        self.db.commit()
        self.assertEqual(["run-timeout", "run-1"], [item.id for item in requeue])
        self.assertEqual("pending", timeout_parent.agent_status)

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

        reconciled = await self.repository.reconcile_expired_leases(
            now=now + timedelta(seconds=10),
        )
        self.db.commit()

        self.assertEqual(["run-orphan-no-lease"], [item.id for item in reconciled])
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
