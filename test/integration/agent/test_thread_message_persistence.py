"""通过 SQLite 验证 checkpoint、部分输出和 Run 的事务边界。"""

import json
from datetime import UTC, datetime

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.types import StateSnapshot
from sqlalchemy import delete, text
from sqlalchemy.exc import IntegrityError

from backend.api.router.controller_v1.agents.schemas import ThreadMessageResponse
from backend.infrastructure.database.models import AgentRun, AgentSession, Message
from backend.services.agent_service.base_context import BaseContext
from backend.services.agent_service.execution import checkpoint_messages
from backend.services.agent_service.repositories import AgentMessageRepository, AgentRunRepository
from backend.services.agent_service.repositories.model_message_audit_repository import ModelMessageAuditRepository
from backend.services.agent_service.repositories.tool_message_audit_repository import ToolMessageAuditRepository
from backend.services.agent_service.sessions.public_items import _message_process_response
from test.support.sqlite import SQLiteChatTestCase


class ThreadMessagePersistenceTest(SQLiteChatTestCase):
    async def asyncSetUp(self):
        self.session.add(AgentSession(id=1, uid="user-1", thread_id="thread-1", agent_id="leader", title="test"))
        self.session.flush()
        self.run = AgentRun(
            id="run-1", agent_session_id=1, thread_id="thread-1", uid="user-1",
            agent_id="leader", request_id="request-1", agent_status="pending",
        )
        self.session.add(self.run)
        self.session.flush()
        await AgentRunRepository(self.db).set_running("run-1", worker_id="owner")
        self.session.commit()
        self.messages = AgentMessageRepository(self.db)

    async def checkpoint(self, *messages, worker_id="owner", **kwargs):
        state = StateSnapshot(
            values={"messages": list(messages)}, next=(), config={}, metadata=None,
            created_at=None, parent_config=None, tasks=(), interrupts=(),
        )
        return await checkpoint_messages.save_message_from_langgraph_state(
            db=self.db, thread_id="thread-1", run_id="run-1", worker_id=worker_id, checkpoint=state,
            context=BaseContext(uid="user-1", thread_id="thread-1", run_id="run-1"), **kwargs,
        )

    async def partial(self, *, worker_id="owner", **kwargs):
        return await checkpoint_messages.save_partial_message(
            self.messages, "thread-1", uid="user-1", run_id="run-1", request_id="request-1",
            worker_id=worker_id, full_msg=AIMessage(content="部分输出"), **kwargs,
        )

    async def test_checkpoint_preserves_declarations_without_inventing_executions(self):
        await self.checkpoint(
            HumanMessage(content="计算"),
            AIMessage(
                content=[{"type": "reasoning", "reasoning": "检查"}, {"type": "text", "text": "调用工具"}],
                tool_calls=[
                    {"id": "call-1", "name": "add_numbers", "args": {"a": 17, "b": 25}},
                    {"id": "call-2", "name": "read_file", "args": {"path": "a"}},
                    {"id": "", "name": "unidentified", "args": {}},
                ],
            ),
            ToolMessage(content="42", tool_call_id="call-1"),
            ToolMessage(content="denied", tool_call_id="call-2", status="error"),
            ToolMessage(content="ignored", tool_call_id=""),
            AIMessage(content=[{"index": 0, "text": "42", "type": "text"}]),
        )
        self.assertFalse(self.session.in_transaction())
        self.session.expire_all()
        first, last = self.session.query(Message).order_by(Message.id).all()
        self.assertEqual([(m.role, m.content) for m in (first, last)], [("ai", "调用工具"), ("ai", "42")])
        self.assertEqual(first.msg_metadata["reasoning_content"], "检查")
        calls = first.msg_metadata["tool_calls"]
        self.assertEqual([call["id"] for call in calls], ["call-1", "call-2", ""])
        self.assertEqual(calls[0]["args"], {"a": 17, "b": 25})
        response = ThreadMessageResponse(
            message_id=first.id, role=first.role, image_content=None, message_type=first.message_type,
            status=first.status, request_id=None, run=None, created_at=first.created_at, updated_at=first.updated_at,
            **_message_process_response(first),
        )
        self.assertEqual(response.reasoning_content, "检查")
        self.assertEqual(response.content, "调用工具")
        self.assertEqual(response.tool_calls, [])
        self.assertEqual((self.run.agent_status, self.run.output_message_id), ("completed", last.id))
        # 同一 Run 后续的审计记录不应改变结果查询。
        self.session.add(Message(agent_session_id=1, agent_run_id="run-1", role="ai", content="later"))
        self.session.flush()
        self.assertEqual((await self.messages.get_run_result_message("run-1")).id, last.id)

    async def test_only_matching_checkpoint_closes_a_pending_tool_error(self):
        owner = dict(uid="user-1", thread_id="thread-1", run_id="run-1", request_id="request-1", worker_id="owner")
        now = datetime.now(UTC)
        source = AIMessage(id="model", content="", tool_calls=[{"id": "same", "name": "lookup", "args": {}}])
        self.session.add(Message(
            role="ai", agent_session_id=1, msg_metadata={"langgraph_message_id": "old", "tool_calls": source.tool_calls},
        ))
        await ModelMessageAuditRepository(self.db).start(**owner, operation_id=source.id, sequence=1, started_at=now)
        await self.checkpoint(source, partial_only=True)
        tools = ToolMessageAuditRepository(self.db)
        audit, _ = await tools.start(
            **owner, tool_call_id="same", tool_name="lookup", tool_input={}, sequence=2, started_at=now,
        )
        await tools.observe_error(
            **owner, tool_call_id="same", error_message="pending", finished_at=now, duration_ms=12, finished_sequence=3,
        )
        failure = ToolMessage(content="argument missing", tool_call_id="same", status="error")
        await self.checkpoint(source, failure, partial_only=True)
        self.assertEqual(audit.execution_status, "running")
        await self.checkpoint(
            AIMessage(id="old", content=""), ToolMessage(content="old error", tool_call_id="same", status="error"),
            HumanMessage(content="retry"), source, failure, AIMessage(id="end", content="done"),
        )
        self.session.refresh(audit)
        self.assertEqual((audit.execution_status, audit.duration_ms), ("failed", 12))
        self.assertEqual(audit.msg_metadata["output"]["content"], "argument missing")
        self.assertEqual(audit.msg_metadata["finished_sequence"], 3)
        self.assertNotIn("awaiting_run_terminal", audit.msg_metadata)

    async def test_partial_checkpoint_saves_output_without_settling(self):
        result = await self.checkpoint(AIMessage(content="part"), partial_only=True)
        self.assertIsNone(result)
        self.assertFalse(self.session.in_transaction())
        self.session.expire_all()
        self.assertEqual(self.run.agent_status, "running")
        self.assertEqual(self.session.get(Message, self.run.output_message_id).content, "part")

    async def test_interrupt_checkpoint_commits_waitpoint(self):
        payload = {"name": "ask_user", "questions": [{"question": "继续？"}]}
        await self.checkpoint(interrupt_chunks=[{"pending_interrupt": payload}])
        self.assertFalse(self.session.in_transaction())
        self.session.refresh(self.run)
        self.assertEqual((self.run.agent_status, self.run.error_type), ("interrupted", "ask_user"))
        self.assertEqual(json.loads(self.run.error), payload)
        self.assertEqual(self.run.run_metadata["interrupt"], payload)

    async def test_foreign_worker_cannot_save_checkpoint_or_partial_output(self):
        with self.assertRaisesRegex(RuntimeError, "归属"):
            await self.checkpoint(AIMessage(content="foreign"), worker_id="other")
        self.assertFalse(self.session.in_transaction())
        self.assertIsNone(await self.partial(worker_id="other"))
        self.assertFalse(self.session.in_transaction())
        self.assertEqual(self.session.query(Message).count(), 0)
        self.assertIsNone(self.run.output_message_id)

    async def test_partial_reuses_audit_without_overwriting_a_checkpoint(self):
        audit, _ = await ModelMessageAuditRepository(self.db).start(
            uid="user-1", thread_id="thread-1", worker_id="owner", run_id="run-1",
            request_id="request-1", operation_id="model-1", sequence=1, started_at=datetime.now(UTC),
        )
        result = await self.partial(operation_id="model-1")
        self.assertIs(result, audit)
        self.session.expire_all()
        self.assertEqual((audit.message_type, audit.content), ("text", "部分输出"))
        self.assertEqual(self.run.output_message_id, audit.id)
        audit.content = "complete"
        self.session.commit()
        self.assertIs(await self.partial(operation_id="model-1"), audit)
        self.session.expire_all()
        self.assertEqual(self.session.query(Message).one().content, "complete")

    async def test_partial_error_and_interruption_are_persisted_together(self):
        message = await self.partial(error_message="boom", error_type="unexpected_error", interrupt_run=True)
        self.assertFalse(self.session.in_transaction())
        self.session.expire_all()
        self.assertEqual((message.content, message.role), ("部分输出", "assistant"))
        self.assertEqual((self.run.agent_status, self.run.output_message_id), ("interrupted", message.id))
        self.assertTrue(message.msg_metadata["is_error"])
        self.assertEqual(message.msg_metadata["error_message"], "boom")
        self.assertEqual(message.msg_metadata["error_type"], "unexpected_error")
        self.assertEqual(message.msg_metadata["content"], message.content)

    async def test_failed_interruption_rolls_back_message_and_pointer(self):
        self.session.execute(text("""
            CREATE TRIGGER reject_interrupt BEFORE UPDATE OF agent_status ON agent_run
            WHEN NEW.agent_status = 'interrupted'
            BEGIN SELECT RAISE(ABORT, 'reject interrupt'); END
        """))
        with self.assertRaisesRegex(IntegrityError, "reject interrupt"):
            await self.partial(interrupt_run=True)
        self.assertFalse(self.session.in_transaction())
        self.assertEqual(self.session.query(Message).count(), 0)
        self.assertEqual((self.run.agent_status, self.run.output_message_id), ("running", None))

    async def test_partial_output_without_run_commits_empty_message(self):
        await checkpoint_messages.save_partial_message(self.messages, "thread-1", uid="user-1")
        self.assertFalse(self.session.in_transaction())
        row = self.session.query(Message).one()
        self.assertEqual((row.content, row.agent_run_id), ("", None))

    async def test_deleting_message_clears_output_and_deleting_thread_cascades(self):
        await self.checkpoint(
            AIMessage(content="first", tool_calls=[{"id": "tool", "name": "read_file", "args": {}}]),
            AIMessage(content="last"),
        )
        self.assertEqual(self.session.query(Message).count(), 2)
        self.session.execute(delete(Message).where(Message.id == self.run.output_message_id))
        self.session.refresh(self.run)
        self.assertIsNone(self.run.output_message_id)
        self.session.execute(delete(AgentSession).where(AgentSession.id == 1))
        for model in (AgentRun, Message):
            self.assertEqual(self.session.query(model).count(), 0)
