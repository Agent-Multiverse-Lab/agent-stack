"""Agent Run 终态写入测试。"""

import json
import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.infrastructure.database.models import AgentRun, AgentRunExecution, AgentSession, AgentTurn, CooperationSettings, Message, User
from backend.services.agent_service.execution import runs as run_service
from backend.services.agent_service.models.docker_sandbox import DockerSandbox
from backend.services.agent_service.repositories.agent_run_repository import AgentRunRepository
from test.support.sandbox_cleanup import release_sandbox
from test.support.sqlite import AsyncSessionAdapter


class AgentRunOwnershipTest(unittest.IsolatedAsyncioTestCase):
    """使用真实 SQLite 行验证归属转换；PostgreSQL 行锁竞争需集成验证。"""

    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        AgentRun.metadata.create_all(engine, tables=[
            User.__table__, AgentSession.__table__, AgentTurn.__table__, Message.__table__, AgentRun.__table__,
            AgentRunExecution.__table__,
            CooperationSettings.__table__, DockerSandbox.__table__,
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

        self.session = AsyncSessionAdapter(self.db)
        self.repository = AgentRunRepository(self.session)

    async def test_terminal_write_and_replay_on_legacy_claim(self):
        # 迁移前的认领只有 Run 级 owner，没有 execution。
        payload = {"name": "ask_user", "question": "请选择数据库", "options": ["PostgreSQL", "MySQL"]}
        for status, error, error_type in (
            ("completed", None, None),
            ("failed", "boom", "RuntimeError"),
            ("cancelled", None, None),
            ("interrupted", json.dumps(payload, ensure_ascii=False), "ask_user"),
        ):
            with self.subTest(status=status):
                run = self.run
                run.agent_status = "cancel_requested" if status == "cancelled" else "running"
                run.worker_id = "owner"
                run.finished_at = None
                run.run_metadata = {"model": "test-model"}
                run.error, run.error_type = "old", "OldError"
                self.db.flush()
                result = await self.repository.set_agent_terminal(
                    run.id, worker_id="owner", status=status, error=error, error_type=error_type,
                )
                self.assertTrue(result.changed)
                self.db.refresh(run)
                self.assertEqual((run.agent_status, run.error, run.error_type), (status, error, error_type))
                self.assertIsNotNone(run.finished_at)
                if status == "interrupted":
                    self.assertEqual(run.run_metadata, {"model": "test-model", "interrupt": payload})

                finished = run.finished_at
                replay = await self.repository.set_agent_terminal(run.id, worker_id="owner", status="failed")
                self.assertFalse(replay.changed)
                self.db.refresh(run)
                self.assertEqual((run.agent_status, run.finished_at, run.error), (status, finished, error))

    async def test_rejects_non_terminal_status(self):
        with self.assertRaisesRegex(ValueError, "running"):
            await self.repository.set_agent_terminal("run-1", worker_id="owner", status="running")
        self.db.refresh(self.run)
        self.assertEqual(self.run.agent_status, "pending")

    async def test_only_one_attempt_claims_and_finishes_the_run(self):
        claimed = await self.repository.set_running("run-1", worker_id="worker-a:1")
        self.assertIs(claimed, self.run)
        self.db.commit()
        for token in ("worker-b:1", "worker-a:1", "worker-a:2"):
            self.assertIsNone(await self.repository.set_running("run-1", worker_id=token))
        terminal = await self.repository.set_agent_terminal(
            "run-1", worker_id="worker-b:1", status="failed",
        )
        self.assertFalse(terminal.changed)
        self.assertEqual(self.run.agent_status, "running")
        terminal = await self.repository.set_agent_terminal(
            "run-1", worker_id="worker-a:1", status="completed",
        )
        self.assertTrue(terminal.changed)
        self.assertEqual(self.run.agent_status, "completed")

    async def test_retry_reclaims_with_new_token_and_rejects_old_writes(self):
        await self.repository.set_running("run-1", worker_id="worker-a:1")
        self.assertFalse(await self.repository.release_for_retry("run-1", worker_id="worker-b:1"))
        self.assertTrue(await self.repository.release_for_retry("run-1", worker_id="worker-a:1"))
        self.assertIsNone(self.run.worker_id)
        self.assertEqual(self.run.agent_status, "pending")
        self.db.commit()
        self.assertIsNone(await self.repository.set_running("run-1", worker_id="worker-a:2"))
        await release_sandbox(self.db, "run-1")
        self.assertIs(self.run, await self.repository.set_running("run-1", worker_id="worker-a:2"))
        self.db.commit()

        terminal = await self.repository.set_agent_terminal(
            "run-1", worker_id="worker-a:1", status="failed",
        )
        self.assertFalse(terminal.changed)
        self.assertFalse(await self.repository.release_for_retry("run-1", worker_id="worker-a:1"))
        with self.assertRaisesRegex(RuntimeError, "归属不匹配"):
            await self.repository.set_output_message(
                run_id="run-1", worker_id="worker-a:1", output_message_id=9,
            )
        self.assertIsNone(self.run.output_message_id)
        await self.repository.set_output_message(
            run_id="run-1", worker_id="worker-a:2", output_message_id=9,
        )
        self.assertEqual(self.run.output_message_id, 9)

    async def test_cancel_keeps_owner_and_only_owner_finalizes(self):
        await self.repository.set_running("run-1", worker_id="worker-a:1")
        await self.repository.request_cancel("run-1")
        self.assertEqual(self.run.worker_id, "worker-a:1")
        self.assertIsNone(await self.repository.set_running("run-1", worker_id="worker-b:1"))
        for token in (None, "worker-b:1"):
            terminal = await self.repository.set_agent_terminal(
                "run-1", worker_id=token, status="cancelled",
            )
            self.assertFalse(terminal.changed)
        terminal = await self.repository.set_agent_terminal(
            "run-1", worker_id="worker-a:1", status="cancelled",
        )
        self.assertTrue(terminal.changed)

    async def test_cancel_before_claim_is_terminal_and_never_creates_an_attempt(self):
        await self.repository.request_cancel("run-1")
        self.assertEqual(self.run.agent_status, "cancelled")
        await self.repository.set_running("run-1", worker_id="worker-a:1")
        self.assertFalse(await self.repository.release_for_retry("run-1", worker_id="worker-a:1"))
        self.assertEqual(self.run.agent_status, "cancelled")
        self.assertIsNone(self.run.worker_id)
        self.assertEqual(0, self.db.query(AgentRunExecution).count())

    async def test_cancel_during_execution_cannot_be_released_for_retry(self):
        await self.repository.set_running("run-1", worker_id="worker-a:1")
        await self.repository.request_cancel("run-1")
        self.assertFalse(await self.repository.release_for_retry("run-1", worker_id="worker-a:1"))
        self.assertIsNone(await self.repository.set_running("run-1", worker_id="worker-b:1"))
        self.assertEqual(self.run.agent_status, "cancel_requested")
        self.assertEqual(self.run.worker_id, "worker-a:1")

    async def test_queue_failure_without_token_cannot_modify_claimed_run(self):
        await self.repository.set_running("run-1", worker_id="worker-a:1")
        terminal = await self.repository.set_agent_terminal("run-1", status="failed")
        self.assertFalse(terminal.changed)
        self.assertEqual(self.run.agent_status, "running")

    async def test_queue_failure_can_finalize_unclaimed_run(self):
        terminal = await self.repository.set_agent_terminal("run-1", status="failed")
        self.assertTrue(terminal.changed)
        self.assertEqual(self.run.agent_status, "failed")

    async def test_subagent_claim_and_stop_check_are_independent_of_parent_terminal_status(self):
        await self.repository.set_running("run-1", worker_id="worker-a:1")
        sub_run = AgentRun(
            id="sub-1",
            uid="user-1",
            agent_session_id=1,
            thread_id="thread-sub-1",
            agent_id="search_agent",
            run_type="subagent",
            created_by_run_id="run-1",
            agent_status="pending",
        )
        self.db.add(sub_run)
        self.db.commit()

        await self.repository.set_running("sub-1", worker_id="worker-b:1")
        self.assertEqual("running", sub_run.agent_status)
        await self.repository.set_agent_terminal(
            "run-1", worker_id="worker-a:1", status="completed"
        )
        stop = await self.repository.check_run_stopped("sub-1", worker_id="worker-b:1")
        self.assertFalse(stop.stopped)
        self.assertIsNone(stop.reason)

        sub_late = AgentRun(
            id="sub-2",
            uid="user-1",
            agent_session_id=1,
            thread_id="thread-sub-2",
            agent_id="search_agent",
            run_type="subagent",
            created_by_run_id="run-1",
            agent_status="pending",
        )
        self.db.add(sub_late)
        self.db.commit()
        claimed_late = await self.repository.set_running("sub-2", worker_id="worker-c:1")
        self.assertIs(claimed_late, sub_late)
        self.assertEqual("running", sub_late.agent_status)

    async def test_get_child_for_parent_allows_resumed_run_in_same_agent_session(self):
        self.run.agent_status = "interrupted"
        sub_run = AgentRun(
            id="sub-1",
            uid="user-1",
            agent_session_id=2,
            thread_id="thread-sub-1",
            agent_id="search_agent",
            run_type="subagent",
            created_by_run_id="run-1",
            agent_status="completed",
        )
        resumed_parent = AgentRun(
            id="run-resume-1",
            uid="user-1",
            agent_session_id=1,
            thread_id="thread-1",
            agent_id="LeaderAgent",
            run_type="resume",
            created_by_run_id="run-1",
            agent_status="running",
        )
        other_agent_session_parent = AgentRun(
            id="run-other-session",
            uid="user-1",
            agent_session_id=99,
            thread_id="thread-99",
            agent_id="LeaderAgent",
            run_type="chat",
            agent_status="running",
        )
        self.db.add_all([sub_run, resumed_parent, other_agent_session_parent])
        self.db.commit()

        same_run_found = await self.repository.get_subagent_run_for_parent(
            run_id="sub-1",
            parent_run_id="run-1",
        )
        self.assertIsNotNone(same_run_found)
        self.assertEqual("sub-1", same_run_found.id)

        resumed_found = await self.repository.get_subagent_run_for_parent(
            run_id="sub-1",
            parent_run_id="run-resume-1",
        )
        self.assertIsNotNone(resumed_found)
        self.assertEqual("sub-1", resumed_found.id)

        other_session_found = await self.repository.get_subagent_run_for_parent(
            run_id="sub-1",
            parent_run_id="run-other-session",
        )
        self.assertIsNone(other_session_found)

    async def test_user_cannot_cancel_a_subagent_directly(self):
        self.run.run_type = "subagent"
        self.run.agent_status = "running"
        self.db.commit()
        with self.assertRaisesRegex(run_service.AgentRunConflictError, "子智能体运行不支持直接取消"):
            await run_service.cancel_agent_run(run_id="run-1", current_user_id="user-1", db=self.session)
        self.assertEqual(self.run.agent_status, "running")
        self.assertFalse(self.db.dirty)

    async def test_unresumed_interrupted_blocks_delete_and_can_cancel(self):
        self.run.agent_status = "interrupted"
        self.db.commit()

        self.assertTrue(
            await self.repository.has_active_for_agent_sessions(
                agent_session_ids=[1], uid="user-1"
            )
        )

        result = await run_service.cancel_agent_run(run_id="run-1", current_user_id="user-1", db=self.session)
        self.assertEqual(result["status"], "cancelled")
        self.db.expire_all()
        self.assertEqual(self.run.agent_status, "cancelled")
        self.assertIsNotNone(self.run.finished_at)
        self.assertFalse(
            await self.repository.has_active_for_agent_sessions(
                agent_session_ids=[1], uid="user-1"
            )
        )

    async def test_resumed_interrupted_is_not_active_and_cancel_keeps_status(self):
        self.run.agent_status = "interrupted"
        resume_child = AgentRun(
            id="run-resume-1",
            uid="user-1",
            agent_session_id=1,
            thread_id="thread-1",
            agent_id="LeaderAgent",
            run_type="resume",
            created_by_run_id="run-1",
            agent_status="completed",
        )
        self.db.add(resume_child)
        self.db.commit()

        self.assertFalse(
            await self.repository.has_active_for_agent_sessions(
                agent_session_ids=[1], uid="user-1"
            )
        )
        unchanged = await self.repository.request_cancel("run-1")
        self.db.commit()
        self.assertEqual(unchanged.agent_status, "interrupted")



if __name__ == "__main__":
    unittest.main()
