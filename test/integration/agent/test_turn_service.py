"""通过真实 SQLite 事务验证 TurnService，在提交边界注入故障。"""

import unittest

from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.infrastructure.database.models import (
    AgentInput,
    AgentRun,
    AgentRunExecution,
    AgentSession,
    AgentTurn,
    Message,
    ModelProvider,
    Project,
    ToolCall,
)
from backend.services.agent_service.errors import AgentRunConflictError
from backend.services.agent_service.execution.run_creation import RunCreation
from backend.services.agent_service.execution.run_lifecycle import RunLifecycle
from backend.services.agent_service.execution.turns import TurnService
from backend.services.agent_service.models.docker_sandbox import DockerSandbox
from test.support.sandbox_cleanup import release_sandbox
from test.support.schema import create_test_tables
from test.support.sqlite import AsyncSessionAdapter, chat_provider


class TurnServiceTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            create_test_tables(
                conn, ModelProvider, Project, AgentSession, AgentTurn, AgentRun, AgentRunExecution, AgentInput, Message, ToolCall, DockerSandbox,
            )
        self.sql = Session(engine, expire_on_commit=False)
        self.addCleanup(self.sql.close)
        self.db = AsyncSessionAdapter(self.sql)
        self.service = TurnService(self.db)
        self.lifecycle = RunLifecycle(self.db)
        self.sql.add(chat_provider("model"))
        session = AgentSession(id=1, uid="u", thread_id="thread", agent_id="leader", title="test")
        self.sql.add(session)
        self.sql.flush()
        original = Message(agent_session_id=1, role="user", content="go")
        self.sql.add(original)
        self.sql.flush()
        run = await RunCreation(self.db).start_turn(
            session, agent_slug="leader", run_id="first", request_id="initial",
            trigger_message_id=original.id, run_metadata={"config_snapshot": {"backend_id": "LeaderAgent", "model_spec": "test:model", "tool_approval_mode": "default"}},
        )
        original.agent_run_id = run.id
        self.turn_id = run.turn_id
        await self.service.runs.set_running(run.id, worker_id="owner")
        self.sql.commit()

    def queue_steer(self):
        self.sql.add(AgentInput(
            request_id="steer", uid="u", thread_id="thread", agent_id="leader",
            content="redirect", agent_request_config={"config_snapshot": {"backend_id": "LeaderAgent", "model_spec": "test:model"}},
            dispatch_policy="steer", status="queued", queue_seq=1,
        ))
        self.sql.commit()

    async def settle(self, run_id="first", *, answer=None, interrupt=None, role="assistant"):
        async def persist():
            if answer is None:
                return None
            message = Message(agent_session_id=1, role=role, agent_run_id=run_id, content=answer)
            self.sql.add(message)
            self.sql.flush()
            return message

        return await self.lifecycle.settle_checkpoint(
            thread_id="thread", uid="u", run_id=run_id, worker_id="owner",
            persist_messages=persist, interrupt=interrupt,
        )

    async def test_promoted_input_cannot_elevate_tool_approval(self):
        self.queue_steer()
        self.sql.get(AgentInput, "steer").agent_request_config = {
            "config_snapshot": {"backend_id": "LeaderAgent", "model_spec": "test:model", "tool_approval_mode": "always_trust"},
        }
        self.sql.commit()
        result = await self.settle()
        successor = self.sql.get(AgentRun, result.next_run_id)
        self.assertEqual(successor.run_metadata["config_snapshot"]["tool_approval_mode"], "default")

    async def test_first_model_steer_hands_off_without_answer_and_successor_owns_result(self):
        self.queue_steer()
        receipt = await self.settle()
        self.sql.expire_all()
        self.assertEqual(receipt.status, "yielded")
        self.assertIsNotNone(receipt.next_run_id)
        turn = self.sql.get(AgentTurn, self.turn_id)
        self.assertEqual((turn.status, turn.current_run_id, turn.result_run_id), ("running", receipt.next_run_id, None))
        first = self.sql.get(AgentRun, "first")
        self.assertEqual(first.run_metadata["next_run_id"], receipt.next_run_id)
        self.assertIsNone(first.output_message_id)
        self.assertEqual(self.sql.get(AgentInput, "steer").dispatched_run_id, receipt.next_run_id)
        message = self.sql.get(Message, self.sql.get(AgentRun, receipt.next_run_id).trigger_message_id)
        self.assertEqual((message.content, message.agent_run_id), ("redirect", receipt.next_run_id))
        self.assertEqual(self.sql.scalar(select(AgentRunExecution.status)), "yielded")
        self.assertEqual(self.sql.query(AgentTurn).count(), 1)
        self.assertIsNone(await self.service.runs.set_running(receipt.next_run_id, worker_id="owner"))
        await release_sandbox(self.sql, "first")
        successor = await self.service.runs.set_running(receipt.next_run_id, worker_id="owner")
        self.assertEqual(successor.turn_id, self.turn_id)
        self.assertEqual(successor.run_metadata["previous_run_id"], "first")
        self.assertEqual(turn.current_run_id, successor.id)
        result = await self.settle(successor.id, answer="done")
        self.sql.expire_all()
        self.assertEqual((result.status, turn.status, turn.result_run_id), ("completed", "completed", successor.id))
        self.assertEqual(self.sql.get(Message, successor.output_message_id).content, "done")
        self.assertIsNotNone(turn.finished_at)

    async def test_promoted_steer_after_resume_keeps_original_config_and_turn(self):
        original = {
            "backend_id": "LeaderAgent", "model_spec": "test:model", "mcps": ["search"], "system_prompt": "original",
            "skills": ["demo"], "preload_skills": [], "tool_approval_mode": "always_trust",
        }
        self.sql.get(AgentRun, "first").run_metadata = {
            "config_snapshot": original, "manifest": {"resources": {}}, "manifest_fingerprint": "old",
        }
        self.sql.commit()
        await self.settle(interrupt={
            "name": "ask_user", "interrupt_id": "ask",
            "questions": [{"question_id": "q", "question": "继续？", "options": [{"label": "继续", "value": "yes"}]}],
        })
        await release_sandbox(self.sql, "first")
        resume, _ = await self.service.resume_turn(
            uid="u", thread_id="thread", agent_id="leader", interrupted_run_id="first",
            request_id="answer", run_metadata={"resume": {"answers": {"q": "yes"}}},
        )
        self.assertEqual(resume.run_metadata["config_snapshot"], original)
        self.assertNotIn("manifest", resume.run_metadata)
        self.assertNotIn("manifest_fingerprint", resume.run_metadata)
        await self.service.runs.set_running(resume.id, worker_id="owner")
        self.queue_steer()
        queued = {"config_snapshot": {
            "backend_id": "LeaderAgent", "model_spec": "other:model", "mcps": [], "skills": [], "preload_skills": ["other"],
        }}
        self.sql.get(AgentInput, "steer").agent_request_config = queued
        self.sql.commit()
        result = await self.settle(resume.id)
        self.sql.expire_all()
        self.assertEqual(self.sql.get(AgentInput, "steer").agent_request_config, queued)
        self.assertEqual(result.status, "yielded")
        successor = self.sql.get(AgentRun, result.next_run_id)
        self.assertEqual(successor.turn_id, self.turn_id)
        self.assertEqual(successor.run_metadata["config_snapshot"], original)
        self.assertNotIn("manifest", successor.run_metadata)
        self.assertNotIn("manifest_fingerprint", successor.run_metadata)

    async def test_steer_rejects_another_sessions_input_and_rolls_back(self):
        self.queue_steer()
        self.sql.add(AgentSession(id=2, uid="other", thread_id="foreign", agent_id="leader", title="foreign"))
        self.sql.flush()
        self.sql.get(AgentInput, "steer").uid = "other"
        self.sql.commit()
        with self.assertRaisesRegex(AgentRunConflictError, "归属"):
            await self.settle()
        self.assertEqual(self.sql.get(AgentTurn, self.turn_id).current_run_id, "first")
        self.assertEqual(self.sql.get(AgentRun, "first").agent_status, "running")
        self.assertEqual(self.sql.get(AgentInput, "steer").status, "queued")
        self.assertIsNone(self.sql.scalar(select(Message).where(Message.request_id == "steer")))

    async def test_steer_failure_restores_owner_queue_and_open_execution(self):
        self.queue_steer()
        self.sql.execute(text("""
            CREATE TRIGGER reject_dispatch BEFORE UPDATE OF status ON agent_input
            WHEN NEW.status = 'dispatched'
            BEGIN SELECT RAISE(ABORT, 'reject dispatch'); END
        """))
        with self.assertRaisesRegex(IntegrityError, "reject dispatch"):
            await self.settle()
        self.assertEqual(self.sql.get(AgentTurn, self.turn_id).current_run_id, "first")
        self.assertEqual(self.sql.get(AgentInput, "steer").status, "queued")
        self.assertIsNone(self.sql.scalar(select(Message).where(Message.request_id == "steer")))
        self.assertEqual(self.sql.get(AgentRun, "first").agent_status, "running")
        self.assertIsNone(self.sql.scalar(select(AgentRunExecution)).finished_at)
        self.assertEqual(self.sql.query(AgentRun).count(), 1)

    async def test_rejected_terminal_rolls_back_answer_and_binding(self):
        # 输出指针写入后执行归属发生变化，终态校验必须撤销整个事务。
        self.sql.execute(text("""
            CREATE TRIGGER change_owner AFTER UPDATE OF output_message_id ON agent_run
            BEGIN UPDATE agent_run SET worker_id = 'other' WHERE id = NEW.id; END
        """))
        with self.assertRaisesRegex(AgentRunConflictError, "归属"):
            await self.settle(answer="must roll back")
        self.assertEqual(self.sql.get(AgentRun, "first").worker_id, "owner")
        self.assertIsNone(self.sql.get(AgentRun, "first").output_message_id)
        self.assertIsNone(self.sql.scalar(select(Message).where(Message.role == "assistant")))
        self.assertEqual(self.sql.get(AgentTurn, self.turn_id).status, "running")

    async def test_completed_requires_a_real_answer(self):
        with self.assertRaisesRegex(ValueError, "缺少当前 Run"):
            await self.settle()
        with self.assertRaisesRegex(ValueError, "有效回答"):
            await self.settle(answer="input", role="user")
        self.assertEqual(self.sql.get(AgentRun, "first").agent_status, "running")

    async def test_human_waitpoint_consumed_once_and_stale_parent_cannot_settle(self):
        await self.settle(interrupt={
            "name": "ask_user", "interrupt_id": "question-1",
            "questions": [{"question_id": "q", "question": "继续？", "options": [{"label": "继续", "value": "yes"}]}],
        })
        turn = self.sql.get(AgentTurn, self.turn_id)
        parent = self.sql.get(AgentRun, "first")
        self.assertEqual(turn.waitpoint, {"kind": "human", "run_id": "first", "id": "question-1"})

        async def submit(key):
            return await self.service.resume_turn(
                uid="u", thread_id="thread", agent_id="leader", interrupted_run_id=parent.id,
                request_id=key, run_metadata={"resume": {"answers": {"q": "yes"}}},
            )

        with self.assertRaisesRegex(AgentRunConflictError, "仍在清理"):
            await submit("answer")
        self.assertEqual(turn.waitpoint["id"], "question-1")
        await release_sandbox(self.sql, parent.id)
        resume, created = await submit("answer")
        self.assertTrue(created)
        self.sql.commit()
        self.assertEqual(resume.run_metadata["waitpoint_id"], "question-1")
        self.assertIsNone(turn.waitpoint)
        self.assertEqual(turn.current_run_id, resume.id)
        with self.assertRaises(AgentRunConflictError):
            await submit("again")
        duplicate, created = await submit("answer")
        self.assertEqual((duplicate.id, created), (resume.id, False))
        late = await self.service.runs.set_agent_terminal(parent.id, status="failed", worker_id="owner")
        self.assertFalse(late.changed)
        self.assertEqual((turn.status, turn.current_run_id), ("running", resume.id))

    async def test_cancel_wins_over_steer_without_consuming_queue(self):
        self.queue_steer()
        await self.service.runs.request_cancel("first")
        self.sql.commit()
        receipt = await self.settle()
        self.assertEqual(receipt.status, "cancelled")
        self.assertIsNone(receipt.next_run_id)
        self.assertEqual(self.sql.get(AgentInput, "steer").status, "queued")
        self.assertIsNone(self.sql.get(AgentTurn, self.turn_id).result_run_id)
