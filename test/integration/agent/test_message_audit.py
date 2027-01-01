"""消息审计：Model/Tool 生命周期、单调耗时与普通历史隔离。"""

import unittest
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from functools import partial
from time import monotonic
from types import SimpleNamespace

from langchain_core.messages import AIMessage, ToolMessage
from langgraph.types import Command
from sqlalchemy import create_engine, select
from sqlalchemy import event as sql_event
from sqlalchemy.orm import Session

from backend.infrastructure.database.models import (
    MODEL_AUDIT_MESSAGE_TYPE,
    TOOL_AUDIT_MESSAGE_TYPE,
    AgentRun,
    AgentRunExecution,
    AgentSession,
    AgentTurn,
    Message,
    User,
)
from backend.services.agent_service.event_types import AgentSessionEventType as EventType
from backend.services.agent_service.execution import runner as thread_service
from backend.services.agent_service.execution.agent_stream import AgentStreamResult, process_agent_stream
from backend.services.agent_service.execution.message_audit import MessageAuditCollector
from backend.services.agent_service.repositories.agent_message_repository import AgentMessageRepository
from backend.services.agent_service.repositories.agent_run_repository import AgentRunRepository
from backend.services.agent_service.repositories.model_message_audit_repository import (
    ModelMessageAuditRepository,
)
from backend.services.agent_service.repositories.tool_message_audit_repository import (
    ToolMessageAuditRepository,
)
from backend.services.agent_service.stream_message import AgentCheckpoint, AgentStreamMessage, GraphEvent, ModelEvent, ToolEvent
from test.support.schema import use_postgres_sessions
from test.support.sqlite import AsyncSessionAdapter


def _collector():
    return MessageAuditCollector(
        uid="user-1",
        run_id="run-1",
        request_id="request-1",
        thread_id="thread-1",
        worker_id="worker-1",
    )


class MessageAuditCollectorTest(unittest.IsolatedAsyncioTestCase):
    async def test_lifecycle_without_position_is_rejected(self):
        collector = _collector()
        for payload in (
            ModelEvent(EventType.MODEL_STARTED, message_id="lc_run--1"),
            ToolEvent(EventType.TOOL_STARTED, "call-1"),
        ):
            with self.assertRaisesRegex(ValueError, "seq"):
                await collector.consume(AgentStreamMessage(payload, timestamp=1))
            with self.assertRaisesRegex(ValueError, "timestamp"):
                await collector.consume(AgentStreamMessage(payload, seq=1, timestamp=True))


class AuditThreadOwnershipTest(unittest.TestCase):
    def test_thread_service_rejects_foreign_thread_before_building_collector(self):
        agent_session = SimpleNamespace(
            uid="user-2",
            thread_id="thread-1",
            deleted_at=None,
        )
        with self.assertRaisesRegex(ValueError, "属于当前用户"):
            thread_service._build_message_audit_collector(
                {
                    "run_id": "run-1",
                    "request_id": "request-1",
                    "worker_id": "worker-1",
                    "uid": "user-1",
                    "thread_id": "thread-1",
                },
                uid="user-1",
                thread_id="thread-1",
                agent_session=agent_session,
            )

    def test_thread_service_rejects_runtime_thread_mismatch(self):
        agent_session = SimpleNamespace(
            uid="user-1",
            thread_id="thread-1",
            deleted_at=None,
        )
        with self.assertRaisesRegex(ValueError, "runtime uid/thread_id"):
            thread_service._build_message_audit_collector(
                {
                    "run_id": "run-1",
                    "request_id": "request-1",
                    "worker_id": "worker-1",
                    "uid": "user-1",
                    "thread_id": "thread-2",
                },
                uid="user-1",
                thread_id="thread-1",
                agent_session=agent_session,
            )


async def _collect_chunks(
    events,
    *,
    audit=None,
) -> list[dict]:
    async def source():
        for event in events:
            yield AgentStreamMessage.from_event(event)
        yield AgentStreamMessage(AgentCheckpoint(SimpleNamespace(values={})))

    return [
        chunk async for chunk in process_agent_stream(
            source(),
            thread_id="thread-1",
            result=AgentStreamResult(),
            audit=audit,
        )
    ]


def delta(text):
    return {"event": "content-block-delta", "delta": {"type": "text-delta", "text": text}}


def _message_event(text, **source):
    message = {**delta(text), "index": 0}
    return {
        "method": "messages",
        "seq": source.get("seq"),
        "params": {
            "data": (message, {"run_id": "model-run-1"}),
            "namespace": ["child"],
            "timestamp": source.get("timestamp"),
        },
    }


class AuditRepositoryTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        AgentRun.metadata.create_all(
            engine,
            tables=[
                User.__table__,
                AgentSession.__table__,
                AgentTurn.__table__,
                Message.__table__,
                AgentRun.__table__,
                AgentRunExecution.__table__,
            ],
        )
        self.db = Session(engine, expire_on_commit=False)
        self.addCleanup(self.db.close)
        self.db.execute(
            User.__table__.insert().values(
                uid="user-1", email="user@example.test", password_hash="unused"
            )
        )
        self.db.execute(
            AgentSession.__table__.insert().values(
                id=1, uid="user-1", thread_id="thread-1", agent_id="agent", title="t"
            )
        )
        self.db.add(
            AgentRun(
                id="run-1",
                uid="user-1",
                agent_session_id=1,
                thread_id="thread-1",
                agent_id="agent",
                agent_status="running",
                worker_id="worker-1",
                request_id="request-1",
            )
        )
        self.db.commit()
        self.session = AsyncSessionAdapter(self.db)

        @asynccontextmanager
        async def sessions():
            with Session(engine, expire_on_commit=False) as session:
                yield AsyncSessionAdapter(session)

        self.enterContext(use_postgres_sessions(sessions))
        self.transactions = []
        sql_event.listen(engine, "begin", self.transactions.append)

    def _messages(self, message_type: str | None = None):
        statement = select(Message).where(Message.agent_run_id == "run-1")
        if message_type is not None:
            statement = statement.where(Message.message_type == message_type)
        return list(self.db.execute(statement).scalars().all())

    def _declare(self, *calls, run_id="run-1", model_id="source", role="assistant", kind=MODEL_AUDIT_MESSAGE_TYPE):
        """构造已完成的模型声明，和流式模型共用消息结构。"""
        run = self.db.get(AgentRun, run_id)
        row = Message(
            agent_session_id=run.agent_session_id, agent_run_id=run.id, request_id=run.request_id,
            role=role, message_type=kind, content="", execution_status="completed",
            operation_id=model_id, msg_metadata={
                "tool_calls": [{"id": call_id, "name": name, "args": args} for call_id, name, args in calls],
            },
        )
        self.db.add(row)
        self.db.commit()
        return row

    async def test_non_lifecycle_events_do_not_open_transactions(self):
        collector = _collector()
        for payload in (
            GraphEvent(EventType.STATE_UPDATED, {}),
            ModelEvent(EventType.OUTPUT_TEXT_DELTA, delta="before start"),
            ToolEvent(EventType.TOOL_OUTPUT_DELTA, "call-1", delta="pending"),
            AgentCheckpoint(SimpleNamespace(values={})),
        ):
            await collector.consume(AgentStreamMessage(payload, seq=1, timestamp=1))
        self.assertEqual(self.transactions, [])

    async def test_tool_logs_correlate_concurrent_calls_without_contents(self):
        self._declare(
            ("a", "search", {"q": "secret-input"}), ("b", "read_file", {}),
            ("c", "blocked", {}), ("d", "wait_inputs", {}),
        )
        audit = _collector()
        events = [
            ToolEvent(EventType.TOOL_STARTED, "a", "search", input={"q": "secret-input"}),
            ToolEvent(EventType.TOOL_STARTED, "b", "read_file"),
            ToolEvent(EventType.TOOL_OUTPUT_DELTA, "a", delta="secret-delta"),
            ToolEvent(EventType.TOOL_FINISHED, "b", output={"content": "secret-result"}),
            ToolEvent(EventType.TOOL_FINISHED, "a", output={"status": "error", "content": "secret-error"}),
            ToolEvent(EventType.TOOL_RESULT, "c", output={"name": "blocked", "status": "error", "content": "secret-policy"}),
            ToolEvent(EventType.TOOL_STARTED, "d", "wait_inputs"),
            ToolEvent(EventType.TOOL_ERROR, "d", message="GraphInterrupt"),
        ]
        with self.assertLogs("s2c") as logs:
            for i, payload in enumerate(events):
                await audit.consume(AgentStreamMessage(payload, seq=i, timestamp=1_777_000_000_000 + i))
        self.assertEqual(len(logs.records), 7)
        self.assertNotIn("secret-", str(logs.output))
        self.assertTrue(all("run_id=run-1 thread_id=thread-1" in line for line in logs.output))
        self.assertIn("tool_call_id=b tool=read_file event=finished status=completed", logs.output[2])
        self.assertRegex(logs.output[3], r"tool_call_id=a tool=search event=finished status=failed duration_ms=\d+")
        self.assertEqual(logs.records[3].levelname, "ERROR")
        self.assertIn("tool=blocked event=result status=failed duration_ms=-", logs.output[4])
        self.assertIn("status=awaiting_terminal", logs.output[-1])
        self.assertIn("reason=GraphInterrupt", logs.output[-1])
        self.assertEqual(logs.records[-1].levelname, "INFO")

    async def test_tool_lifecycle_needs_protocol_seq(self):
        self._declare(("call-2", "search", {}))
        audit = _collector()
        data = {"event": "tool-started", "tool_name": "search", "tool_call_id": "call-2"}
        chunks = await _collect_chunks(
            [
                {"method": "tools", "params": {"data": {**data, "tool_call_id": "call-1"}}},
                {"method": "tools", "seq": 3, "params": {"timestamp": 1_777_000_200_000, "data": data}},
                {"method": "tasks", "seq": 4, "params": {"timestamp": 1_777_000_200_001, "data": {"id": "task"}}},
            ],
            audit=audit,
        )
        [tool] = self._messages(TOOL_AUDIT_MESSAGE_TYPE)
        self.assertEqual((tool.operation_id, tool.sequence), ("call-2", 3))
        self.assertEqual(chunks[1]["type"], "agent.session.turn.tool.started")
        self.assertEqual(chunks[1]["tool_call_id"], "call-2")
        self.assertEqual(chunks[2]["type"], "agent.session.turn.task.updated")

    async def test_without_collectors_stream_still_yields_chunks(self):
        chunks = await _collect_chunks([
            {"method": "values", "params": {"data": {"todos": []}}},
            _message_event("a", seq=6),
            _message_event("OK", seq=8, timestamp=1_777_000_123_789),
        ])
        self.assertEqual(chunks[0]["type"], EventType.STATE_UPDATED)
        self.assertEqual([chunk["delta"] for chunk in chunks[1:]], ["a", "OK"])
        self.assertEqual(chunks[2]["type"], EventType.OUTPUT_TEXT_DELTA)
        self.assertEqual((chunks[2]["namespace"], chunks[2]["seq"], chunks[2]["timestamp"]), (["child"], 8, 1_777_000_123_789))


    async def test_thread_filter_precedes_audit_and_model_ids_fall_back_to_run(self):
        def model_event(seq, data, thread="thread-1"):
            return {
                "method": "messages", "seq": seq,
                "params": {"timestamp": 100 + seq, "data": (data, {"run_id": "model", "thread_id": thread})},
            }

        thinking = {"event": "content-block-delta", "delta": {"type": "thinking-delta", "thinking": "检查"}}
        nested = {"event": "content-block-delta", "delta": {"fields": {"type": "text-delta", "text": "答案"}}}
        events = [
            model_event(1, {"event": "message-start"}),
            model_event(2, thinking),
            model_event(3, delta("private"), "other"),
            model_event(4, nested),
            model_event(5, {"event": "message-finish"}),
        ]
        incomplete = model_event(6, delta("no timestamp"))
        del incomplete["params"]["timestamp"]
        events.insert(3, incomplete)
        audit = _collector()
        chunks = await _collect_chunks(events, audit=audit)
        self.assertEqual([c["message_id"] for c in chunks], ["model"] * 3)
        self.assertEqual([c["delta"] for c in chunks], ["检查", "no timestamp", "答案"])
        [row] = self._messages(MODEL_AUDIT_MESSAGE_TYPE)
        self.assertEqual((row.operation_id, row.content), ("model", "答案"))
        self.assertEqual(row.msg_metadata["reasoning_content"], "检查")
        self.assertEqual(thinking["delta"]["type"], "thinking-delta")
        self.assertIn("fields", nested["delta"])

    async def test_command_cannot_expose_unrelated_graph_state(self):
        command = Command(update={"messages": [ToolMessage(content="private", tool_call_id="other")]})
        audit = _collector()
        for kind, output in (
            ("tool-finished", command),
            ("tool-result", command),
            ("tool-finished", ToolMessage(content="private", tool_call_id="other")),
        ):
            data = {"event": kind, "tool_call_id": "current", "output": output}
            event = {"method": "tools", "seq": 1, "params": {"timestamp": 123, "data": data}}
            with self.subTest(event=kind), self.assertRaisesRegex(ValueError, "ToolMessage"):
                await _collect_chunks([event], audit=audit)
        self.assertEqual(self.transactions, [])

    async def test_one_collector_binds_executed_and_blocked_tools_to_declaring_message(self):
        collector = _collector()
        metadata = {"run_id": "langchain-model-run-1"}
        start = {"event": "message-start", "id": "lc_run--1", "metadata": {"provider": "openai"}}
        usage = {"input_tokens": 8, "output_tokens": 2, "total_tokens": 10}
        finish = {"event": "message-finish", "usage": usage, "metadata": {"model_name": "deterministic-chat"}}
        tool = {"tool_call_id": "call-1", "tool_name": "calculator"}
        block = {"type": "tool_call", "id": "call-1", "name": "calculator", "args": {"a": 1}}
        rejected = {**block, "id": "blocked", "args": {"a": 2}}
        payloads = [
            ModelEvent.from_message(start, metadata),
            ModelEvent(EventType.REASONING_DELTA, metadata, delta="Check."),
            ModelEvent(EventType.OUTPUT_TEXT_DELTA, metadata, delta="hello"),
            ModelEvent(EventType.TOOL_CALL_ADDED, metadata, block=block),
            ModelEvent(EventType.TOOL_CALL_ADDED, metadata, block=rejected),
            ModelEvent.from_message(finish, metadata),
            ToolEvent.from_data({"event": "tool-started", **tool, "input": {"a": 1}}),
            ToolEvent.from_data({"event": "tool-finished", **tool, "output": {"content": "3"}}),
            ToolEvent.from_data({
                "event": "tool-result", "tool_call_id": "blocked",
                "output": {"name": "calculator", "status": "error", "content": "denied"},
            }),
        ]
        timestamp = 1_777_000_123_456

        async def source():
            for seq, payload in enumerate(payloads, 7):
                yield AgentStreamMessage(payload, namespace=("model:abc",), seq=seq, timestamp=timestamp + seq - 7)

        started = monotonic()
        stream = process_agent_stream(source(), thread_id="thread-1", result=AgentStreamResult(), audit=collector)
        chunks = [chunk async for chunk in stream]
        elapsed_ms = (monotonic() - started) * 1000
        self.assertEqual(len(self.transactions), 5)
        self.assertEqual(collector.last_model_operation_id, "lc_run--1")
        self.assertEqual(chunks[-1]["type"], EventType.TOOL_RESULT)
        model, executed, blocked = sorted(self._messages(), key=lambda row: row.sequence)
        self.assertEqual((model.sequence, executed.sequence, blocked.sequence), (7, 13, 15))
        self.assertEqual((model.content, model.usage), ("hello", usage))
        self.assertLessEqual(0, executed.duration_ms)
        self.assertLessEqual(executed.duration_ms, elapsed_ms + 1)
        self.assertLessEqual(model.duration_ms, elapsed_ms + 1)
        self.assertEqual(model.started_at.replace(tzinfo=UTC), datetime.fromtimestamp(timestamp / 1000, UTC))
        self.assertEqual(model.msg_metadata["model_run_id"], metadata["run_id"])
        self.assertEqual(model.msg_metadata["namespace"], ["model:abc"])
        self.assertEqual(model.msg_metadata["reasoning_content"], "Check.")
        self.assertEqual(model.msg_metadata["content"], [block, rejected])
        self.assertEqual(model.msg_metadata["tool_calls"], [
            {"id": "call-1", "name": "calculator", "args": {"a": 1}},
            {"id": "blocked", "name": "calculator", "args": {"a": 2}},
        ])
        self.assertEqual(model.msg_metadata["finished_sequence"], 12)
        self.assertEqual(model.msg_metadata["start_metadata"], start["metadata"])
        self.assertEqual(model.msg_metadata["finish_metadata"], finish["metadata"])
        for row in (executed, blocked):
            self.assertEqual(row.content, "")
            self.assertEqual(row.msg_metadata["source_model_message_id"], model.id)
            self.assertEqual(row.msg_metadata["source_model_operation_id"], model.operation_id)
        self.assertEqual(executed.msg_metadata["output"], {"content": "3"})
        self.assertEqual(executed.msg_metadata["finished_sequence"], 14)
        self.assertEqual(blocked.msg_metadata["input"], {"a": 2})
        self.assertEqual((blocked.msg_metadata["output"]["content"], blocked.execution_status), ("denied", "failed"))
        self.assertIsNone(blocked.duration_ms)
        self.assertIsNone(blocked.started_at)

    async def test_returned_tool_error_survives_cancellation_of_a_later_step(self):
        self._declare(("same", "lookup", {}), model_id="source")
        audit = _collector()
        start = ToolEvent(EventType.TOOL_STARTED, "same", "lookup")
        error = ToolEvent(EventType.TOOL_ERROR, "same", message="ValidationError")
        failure = ToolMessage(content="invalid input", status="error", tool_call_id="same")
        stale = AIMessage(id="older", content="")
        source = AIMessage(id="source", content="")
        updates = (
            start, error,
            GraphEvent(EventType.STATE_UPDATED, {"messages": [stale, failure]}),
            GraphEvent(EventType.STATE_UPDATED, {"messages": [source, failure]}),
        )

        async def events():
            for seq, payload in enumerate(updates, 1):
                yield AgentStreamMessage(payload, seq=seq, timestamp=1000 + seq)
                if seq == 3:
                    row, = self._messages(TOOL_AUDIT_MESSAGE_TYPE)
                    self.assertEqual(row.execution_status, "running")
                    self.db.rollback()

        # 后续流取消，没有最终快照。Run 收尾也不能把已确认的错误改成中断。
        stream = process_agent_stream(events(), thread_id="thread-1", result=AgentStreamResult(), audit=audit)
        _ = [chunk async for chunk in stream]
        await AgentRunRepository(self.session).close_running_audit_messages("run-1", execution_status="interrupted")
        self.db.expire_all()
        row, = self._messages(TOOL_AUDIT_MESSAGE_TYPE)
        self.assertEqual(row.execution_status, "failed")
        self.assertEqual(row.msg_metadata["output"]["content"], "invalid input")

    async def test_delayed_tool_finish_cannot_close_the_next_declaration(self):
        audit = _collector()

        async def send(seq, payload):
            return await audit.consume(AgentStreamMessage(payload, seq=seq, timestamp=1000 + seq))

        async def declare(seq, model):
            block = {"type": "tool_call", "id": "same", "name": "lookup", "args": {}}
            await send(seq, ModelEvent(EventType.MODEL_STARTED, message_id=model))
            await send(seq + 1, ModelEvent(EventType.TOOL_CALL_ADDED, block=block))
            await send(seq + 2, ModelEvent(EventType.MODEL_COMPLETED))

        start = ToolEvent(EventType.TOOL_STARTED, "same", "lookup")
        first = ToolEvent(EventType.TOOL_FINISHED, "same", output={"content": "first"})
        await declare(1, "model-a")
        await send(4, start)
        await send(5, first)
        await declare(6, "model-b")
        await send(9, start)
        self.assertFalse(await send(5, first))
        await send(10, ToolEvent(EventType.TOOL_FINISHED, "same", output={"content": "second"}))

        tools = ToolMessageAuditRepository(self.session)
        with self.assertRaisesRegex(ValueError, "指定来源"):
            await tools.get(run_id="run-1", operation_id="same")
        for source in self._messages(MODEL_AUDIT_MESSAGE_TYPE):
            row = await tools.get(run_id="run-1", operation_id="same", source_model_message_id=source.id)
            expected = {"model-a": "first", "model-b": "second"}[source.operation_id]
            self.assertEqual(row.msg_metadata["output"]["content"], expected)

    async def _start_model(self, sequence: int = 7):
        return await ModelMessageAuditRepository(self.session).start(
            uid="user-1",
            run_id="run-1",
            request_id="request-1",
            thread_id="thread-1",
            worker_id="worker-1",
            operation_id="lc_run--1",
            sequence=sequence,
            started_at=datetime.now(UTC),
            metadata={"audit_kind": "model"},
        )

    async def test_model_start_is_running_and_finish_records_duration(self):
        message, created = await self._start_model()
        self.db.commit()
        self.assertTrue(created)
        self.assertEqual(message.message_type, MODEL_AUDIT_MESSAGE_TYPE)
        self.assertEqual(message.execution_status, "running")
        self.assertEqual(message.sequence, 7)

        await ModelMessageAuditRepository(self.session).finish(
            uid="user-1",
            run_id="run-1",
            request_id="request-1",
            thread_id="thread-1",
            worker_id="worker-1",
            operation_id="lc_run--1",
            content="hello",
            finished_at=datetime.now(UTC),
            duration_ms=321,
            usage={"total_tokens": 10},
            metadata={"finished_sequence": 8},
        )
        self.db.commit()
        row = self._messages(MODEL_AUDIT_MESSAGE_TYPE)[0]
        self.assertEqual(row.execution_status, "completed")
        self.assertEqual(row.content, "hello")
        self.assertEqual(row.duration_ms, 321)
        self.assertEqual(row.usage, {"total_tokens": 10})
        self.assertEqual(row.msg_metadata["finished_sequence"], 8)

    async def test_duplicate_start_is_idempotent_but_sequence_conflict_fails(self):
        await self._start_model()
        self.db.commit()
        _again, created = await self._start_model()
        self.db.commit()
        self.assertFalse(created)
        with self.assertRaises(ValueError):
            await self._start_model(sequence=9)

    async def test_different_finish_result_cannot_overwrite_completed_row(self):
        await self._start_model()
        self.db.commit()
        repository = ModelMessageAuditRepository(self.session)
        kwargs = dict(
            uid="user-1",
            run_id="run-1",
            request_id="request-1",
            thread_id="thread-1",
            worker_id="worker-1",
            operation_id="lc_run--1",
            finished_at=datetime.now(UTC),
            duration_ms=10,
            usage=None,
        )
        await repository.finish(content="hello", **kwargs)
        self.db.commit()
        await repository.finish(content="hello", **kwargs)
        self.db.commit()
        with self.assertRaises(ValueError):
            await repository.finish(content="different", **kwargs)

    async def test_other_worker_cannot_write_audit(self):
        with self.assertRaises(RuntimeError):
            await ModelMessageAuditRepository(self.session).start(
                uid="user-1",
                run_id="run-1",
                request_id="request-1",
                thread_id="thread-1",
                worker_id="worker-2",
                operation_id="lc_run--1",
                sequence=1,
                started_at=datetime.now(UTC),
            )

    async def test_other_user_cannot_write_audit_for_thread(self):
        with self.assertRaisesRegex(ValueError, "当前用户"):
            await ModelMessageAuditRepository(self.session).start(
                uid="user-2",
                run_id="run-1",
                request_id="request-1",
                thread_id="thread-1",
                worker_id="worker-1",
                operation_id="foreign-operation",
                sequence=1,
                started_at=datetime.now(UTC),
            )
        self.assertEqual(self._messages(), [])

    async def test_reconcile_converts_audit_row_and_keeps_timing(self):
        message, _ = await self._start_model()
        self.db.commit()
        started_at = message.started_at
        repository = ModelMessageAuditRepository(self.session)
        await repository.finish(
            uid="user-1",
            run_id="run-1",
            request_id="request-1",
            thread_id="thread-1",
            worker_id="worker-1",
            operation_id="lc_run--1",
            content="streamed",
            finished_at=datetime.now(UTC),
            duration_ms=120,
            usage=None,
        )
        self.db.commit()

        reconciled = await repository.reconcile_to_history(
            uid="user-1",
            thread_id="thread-1",
            run_id="run-1",
            operation_id="lc_run--1",
            content="final",
            message_metadata={"langgraph_message_id": "lc_run--1"},
        )
        self.db.commit()
        self.assertIsNotNone(reconciled)
        self.assertEqual(reconciled.message_type, "text")
        self.assertEqual(reconciled.content, "final")
        self.assertEqual(reconciled.duration_ms, 120)
        self.assertEqual(reconciled.started_at, started_at)
        self.assertEqual(
            reconciled.msg_metadata["langgraph_message_id"], "lc_run--1"
        )
        self.assertEqual(len(self._messages()), 1)

    async def test_only_one_completed_model_can_declare_a_tool(self):
        repo = ToolMessageAuditRepository(self.session)
        start = dict(
            uid="user-1", run_id="run-1", request_id="request-1", thread_id="thread-1",
            worker_id="worker-1", tool_name="lookup", tool_input={}, sequence=5, started_at=datetime.now(UTC),
        )
        self._declare(("foreign", "lookup", {}), role="user", kind="text", model_id="user-message")
        pending = self._declare(("pending", "lookup", {}), model_id="pending-model")
        pending.execution_status = "running"
        self._declare(
            ("duplicate", "lookup", {}), ("duplicate", "lookup", {}),
            ("mismatch", "other", {}), ("malformed", "lookup", None),
        )
        for call_id in ("missing", "foreign", "pending", "duplicate", "mismatch", "malformed"):
            with self.subTest(call_id=call_id), self.assertRaises(ValueError):
                await repo.start(**start, tool_call_id=call_id)
        self.assertEqual(self._messages(TOOL_AUDIT_MESSAGE_TYPE), [])

    async def test_reused_id_across_resume_requires_an_explicit_declaration(self):
        repo = ToolMessageAuditRepository(self.session)
        current = self.db.get(AgentRun, "run-1")
        current.turn_id, current.run_type, current.created_by_run_id = "turn-1", "resume", "prior"
        self.db.add(AgentRun(
            id="prior", uid="user-1", agent_session_id=1, thread_id="thread-1", agent_id="agent",
            turn_id="turn-1", request_id="request-prior", agent_status="interrupted", run_type="chat",
        ))
        self.db.commit()
        prior = self._declare(("same", "lookup", {"q": "A"}), run_id="prior", model_id="model-a")
        latest = self._declare(("same", "lookup", {"q": "B"}), model_id="model-b")
        owner = dict(
            uid="user-1", run_id="run-1", request_id="request-1", thread_id="thread-1",
            worker_id="worker-1", tool_call_id="same",
        )
        start = dict(**owner, tool_name="lookup", tool_input={"q": "B"}, sequence=5, started_at=datetime.now(UTC))
        blocked = dict(
            **owner, output={"content": "denied", "status": "error"}, error_message="denied",
            finished_at=datetime.now(UTC), sequence=2, namespace=[],
        )
        with self.assertRaisesRegex(ValueError, "歧义"):
            await repo.start(**start)
        with self.assertRaisesRegex(ValueError, "歧义"):
            await repo.record_unstarted_result(**blocked)
        self.assertEqual(self._messages(TOOL_AUDIT_MESSAGE_TYPE), [])

        denied = await repo.record_unstarted_result(**blocked, source_model_message_id=prior.id)
        executed, created = await repo.start(**start, source_model_message_id=latest.id)
        self.assertTrue(created)
        self.assertNotEqual(denied.id, executed.id)
        self.assertEqual(denied.msg_metadata["source_model_message_id"], prior.id)
        self.assertEqual(denied.msg_metadata["input"], {"q": "A"})
        self.assertEqual(executed.msg_metadata["source_model_message_id"], latest.id)
        self.assertEqual(executed.msg_metadata["input"], {"q": "B"})

    async def test_resume_requires_unbroken_ancestry_for_execution_and_rejection(self):
        repo = ToolMessageAuditRepository(self.session)
        current = self.db.get(AgentRun, "run-1")
        current.turn_id, current.run_type, current.created_by_run_id = "turn-1", "resume", "prior"
        for run_id, parent in (("prior", "origin"), ("origin", None)):
            self.db.add(AgentRun(
                id=run_id, uid="user-1", agent_session_id=1, thread_id="thread-1", agent_id="agent",
                turn_id="turn-1", request_id=f"request-{run_id}", agent_status="interrupted",
                run_type="resume" if parent else "chat", created_by_run_id=parent,
            ))
        self.db.commit()
        source = self._declare(
            ("allowed", "lookup", {}), ("rejected", "lookup", {"q": "original"}),
            role="ai", kind="text", run_id="origin", model_id=None,
        )
        source.msg_metadata = {**source.msg_metadata, "langgraph_message_id": "model-origin"}
        self.db.commit()
        owner = dict(uid="user-1", run_id="run-1", request_id="request-1", thread_id="thread-1", worker_id="worker-1")
        start = dict(
            **owner, tool_call_id="allowed", tool_name="lookup", tool_input={},
            sequence=5, started_at=datetime.now(UTC),
        )
        prior = self.db.get(AgentRun, "prior")
        for row, attr, invalid in (
            (current, "run_type", "subagent"), (prior, "uid", "user-2"),
            (prior, "agent_session_id", 2), (prior, "thread_id", "thread-2"),
            (prior, "turn_id", "turn-2"), (prior, "agent_status", "completed"),
            (prior, "created_by_run_id", current.id),
        ):
            original = getattr(row, attr)
            setattr(row, attr, invalid)
            self.db.commit()
            with self.subTest(attr=attr), self.assertRaises(ValueError):
                await repo.start(**start)
            setattr(row, attr, original)
            self.db.commit()
        executed, _ = await repo.start(**start)
        self.assertEqual(executed.msg_metadata["source_model_message_id"], source.id)
        self.assertEqual(executed.msg_metadata["source_model_operation_id"], "model-origin")
        reject = dict(
            **owner, tool_call_id="rejected", output={"content": "denied", "status": "error"},
            error_message="denied", finished_at=datetime.now(UTC), sequence=None, namespace=[],
        )
        approval = {**reject, "source": "approval_rejection"}
        with self.assertRaisesRegex(ValueError, "模型声明"):
            await repo.record_unstarted_result(**approval, source_model_message_id=executed.id)
        rejected = await repo.record_unstarted_result(**approval, source_model_message_id=source.id)
        self.db.commit()
        duplicate = await repo.record_unstarted_result(**approval, source_model_message_id=source.id)
        self.assertEqual(duplicate.id, rejected.id)
        self.assertEqual(rejected.msg_metadata["input"], {"q": "original"})
        self.assertEqual(rejected.msg_metadata["source_model_message_id"], source.id)
        self.assertEqual(rejected.msg_metadata["source"], "approval_rejection")
        self.assertIsNone(rejected.started_at)
        self.assertIsNone(rejected.duration_ms)
        self.assertEqual(rejected.execution_status, "failed")
        with self.assertRaisesRegex(ValueError, "来源不一致"):
            await repo.record_unstarted_result(**reject)
        with self.assertRaisesRegex(ValueError, "不能互相覆盖"):
            await repo.record_unstarted_result(**(approval | {"tool_call_id": "allowed"}), source_model_message_id=source.id)
        with self.assertRaisesRegex(ValueError, "重复 Tool start"):
            await repo.start(**(start | {"tool_call_id": "rejected"}))

    async def test_pending_error_can_be_settled_once_without_losing_timing(self):
        self._declare(("failed", "lookup", {}))
        repo = ToolMessageAuditRepository(self.session)
        owner = dict(
            uid="user-1", run_id="run-1", request_id="request-1", thread_id="thread-1",
            worker_id="worker-1", tool_call_id="failed",
        )
        await repo.start(**owner, tool_name="lookup", tool_input={}, sequence=1, started_at=datetime.now(UTC))
        row = await repo.observe_error(
            **owner, error_message="ToolException", finished_at=datetime.now(UTC), duration_ms=17, finished_sequence=2,
        )
        self.db.commit()
        observed_at = row.finished_at
        kwargs = dict(
            **owner, error_message="bad args", finished_at=datetime.now(UTC), duration_ms=None, finished_sequence=None,
        )
        output = {"tool_call_id": "failed", "content": "bad args", "status": "error"}
        with self.assertRaisesRegex(ValueError, "tool_call_id"):
            await repo.fail(**kwargs, output={**output, "tool_call_id": "other"})
        failed = await repo.fail(**kwargs, output=output)
        self.db.commit()
        await repo.fail(**kwargs, output={**output, "id": "from-checkpoint", "name": "lookup"})
        with self.assertRaisesRegex(ValueError, "不同结果"):
            await repo.fail(**kwargs, output={**output, "content": "changed"})
        self.assertEqual((failed.id, failed.execution_status, failed.content), (row.id, "failed", ""))
        self.assertEqual((failed.duration_ms, failed.finished_at), (17, observed_at))
        self.assertNotIn("awaiting_run_terminal", failed.msg_metadata)
        self.assertEqual(failed.msg_metadata["output"], output)

    async def test_resume_wait_reuses_only_the_checkpointed_tool_call(self):
        self._declare(("wait-1", "wait_for_turns", {"turn_ids": ["turn-1"]}))
        repo = ToolMessageAuditRepository(self.session)
        owner = dict(
            uid="user-1", run_id="run-1", request_id="request-1",
            thread_id="thread-1", worker_id="worker-1", tool_call_id="wait-1",
        )
        start = dict(
            **owner, tool_name="wait_for_turns", tool_input={"turn_ids": ["turn-1"]},
            started_at=datetime.now(UTC),
        )
        row, _ = await repo.start(**start, sequence=26)
        original_start = row.started_at
        await repo.observe_error(
            **owner, error_message="GraphInterrupt", finished_at=datetime.now(UTC),
            duration_ms=15, finished_sequence=27,
        )
        run = self.db.get(AgentRun, "run-1")
        for call_id in (None, "other"):
            run.run_metadata = {"turn_wait": {"groups": [{"tool_call_id": call_id}]}}
            self.db.commit()
            with self.assertRaisesRegex(ValueError, "重复 Tool start"):
                await repo.start(**start, sequence=2)

        run.run_metadata = {"turn_wait": {"groups": [{"tool_call_id": "wait-1"}]}}
        self.db.commit()
        for change in ({"tool_input": {"turn_ids": ["turn-2"]}}, {"tool_name": "calculator"}):
            with self.assertRaisesRegex(ValueError, "重复 Tool start"):
                await repo.start(**(start | change), sequence=2)

        resumed, created = await repo.start(**(start | {"started_at": datetime.now(UTC)}), sequence=2)
        self.assertFalse(created)
        self.assertEqual((resumed.id, resumed.sequence, resumed.started_at), (row.id, 26, original_start))
        self.assertIsNone(resumed.finished_at)
        self.assertIsNone(resumed.duration_ms)
        self.assertFalse({"error_message", "finished_sequence", "awaiting_run_terminal"} & resumed.msg_metadata.keys())
        await repo.complete(
            **owner, output={"content": "ok"}, finished_at=datetime.now(UTC),
            duration_ms=None, finished_sequence=3,
        )
        self.db.commit()
        self.assertEqual(len(self._messages(TOOL_AUDIT_MESSAGE_TYPE)), 1)
        self.assertEqual(resumed.execution_status, "completed")
        with self.assertRaisesRegex(ValueError, "重复 Tool start"):
            await repo.start(**start, sequence=2)

    async def test_unstarted_tool_has_only_one_result_and_no_duration(self):
        self._declare(("blocked", "search", {"q": "first"}))
        repo = ToolMessageAuditRepository(self.session)
        owner = dict(
            uid="user-1", run_id="run-1", request_id="request-1", thread_id="thread-1",
            worker_id="worker-1", tool_call_id="blocked",
        )
        kwargs = dict(
            output={"name": "search", "status": "error", "content": "blocked"},
            error_message="blocked", finished_at=datetime.now(UTC),
            namespace=["child"], sequence=7,
        )
        await repo.record_unstarted_result(**owner, **kwargs)
        self.db.commit()
        await repo.record_unstarted_result(**owner, **kwargs)
        [row] = self._messages(TOOL_AUDIT_MESSAGE_TYPE)
        self.assertEqual((row.execution_status, row.sequence), ("failed", 7))
        self.assertEqual(row.msg_metadata["namespace"], ["child"])
        self.assertIsNone(row.started_at)
        self.assertIsNone(row.duration_ms)
        self.assertIsNotNone(row.finished_at)
        with self.assertRaisesRegex(ValueError, "不同结果"):
            await repo.record_unstarted_result(**owner, **{**kwargs, "output": {"content": "other"}})
        with self.assertRaisesRegex(ValueError, "缺少对应的 start"):
            await repo.complete(
                **{**owner, "tool_call_id": "unknown"}, output={},
                finished_at=datetime.now(UTC), duration_ms=None, finished_sequence=9,
            )

    async def test_tool_audit_lifecycle_and_failure(self):
        self._declare(("call-1", "calculator", {"a": 1}))
        repository = ToolMessageAuditRepository(self.session)
        await repository.start(
            uid="user-1",
            run_id="run-1",
            request_id="request-1",
            thread_id="thread-1",
            worker_id="worker-1",
            tool_call_id="call-1",
            tool_name="calculator",
            tool_input={"a": 1},
            sequence=3,
            started_at=datetime.now(UTC),
        )
        self.db.commit()
        await repository.complete(
            uid="user-1",
            run_id="run-1",
            request_id="request-1",
            thread_id="thread-1",
            worker_id="worker-1",
            tool_call_id="call-1",
            output={"content": "3"},
            finished_at=datetime.now(UTC),
            duration_ms=250,
            finished_sequence=4,
        )
        self.db.commit()
        row = self._messages(TOOL_AUDIT_MESSAGE_TYPE)[0]
        self.assertEqual(row.role, "tool")
        self.assertEqual(row.execution_status, "completed")
        self.assertEqual((row.content, row.msg_metadata["output"]), ("", {"content": "3"}))
        self.assertEqual(row.duration_ms, 250)
        self.assertEqual(row.msg_metadata["tool_name"], "calculator")

    async def test_history_excludes_audit_rows(self):
        await self._start_model()
        self.db.commit()
        history = await AgentMessageRepository(self.session).list_messages(
            agent_session_id=1, limit=50
        )
        self.assertEqual([message.message_type for message in history], [])

        await ModelMessageAuditRepository(self.session).reconcile_to_history(
            uid="user-1",
            thread_id="thread-1",
            run_id="run-1",
            operation_id="lc_run--1",
            content="final",
            message_metadata={"langgraph_message_id": "lc_run--1"},
        )
        self.db.commit()
        history = await AgentMessageRepository(self.session).list_messages(
            agent_session_id=1, limit=50
        )
        self.assertEqual([message.content for message in history], ["final"])

    async def test_history_includes_finished_tool_audit(self):
        self._declare(("call-1", "read_file", {"path": "a"}))
        repository = ToolMessageAuditRepository(self.session)
        await repository.start(
            uid="user-1", run_id="run-1", request_id="request-1", thread_id="thread-1", worker_id="worker-1",
            tool_call_id="call-1", tool_name="read_file", tool_input={"path": "a"},
            sequence=1, started_at=datetime.now(UTC),
        )
        self.db.commit()
        await repository.fail(
            uid="user-1", run_id="run-1", request_id="request-1", thread_id="thread-1", worker_id="worker-1",
            tool_call_id="call-1", output={"content": "denied", "status": "error"},
            error_message="denied", finished_at=datetime.now(UTC), duration_ms=10, finished_sequence=2,
        )
        self.db.commit()
        agent_sessions = AgentMessageRepository(self.session)
        history = await agent_sessions.list_messages(agent_session_id=1, limit=10)
        [tool] = [row for row in history if row.message_type == TOOL_AUDIT_MESSAGE_TYPE]
        self.assertEqual((tool.execution_status, tool.content, tool.msg_metadata["output"]["content"]), ("failed", "", "denied"))

    async def test_latest_agent_tasks_are_saved_before_emitting_and_cleared_in_same_row(self):
        pending = [{"content": "Read", "status": "pending"}]
        completed = [{"content": "Read", "status": "completed"}]
        checkpoint = SimpleNamespace(values={"todos": []})

        async def source():
            for namespace, todos in [((), pending), (("child",), []), ((), pending), ((), completed), ((), [])]:
                yield AgentStreamMessage(GraphEvent(EventType.STATE_UPDATED, {"todos": todos}), namespace=namespace)
            yield AgentStreamMessage(AgentCheckpoint(checkpoint))

        result = AgentStreamResult()
        chunks = process_agent_stream(
            source(), thread_id="thread-1", result=result,
            persist_state=partial(thread_service._persist_agent_state, "run-1", "worker-1"),
        )
        ids = set()
        for todos in (pending, completed, []):
            self.assertEqual((await anext(chunks))["agent_state"], {"agent_todo": todos})
            self.db.expire_all()
            [row] = self._messages("agent_state")
            ids.add(row.id)
            self.assertEqual(row.msg_metadata["agent_state"], {"agent_todo": todos})
        self.assertEqual(len(ids), 1)
        self.assertEqual([item async for item in chunks], [])
        self.assertIs(result.final_checkpoint(), checkpoint)

    async def test_terminal_closes_running_audit_rows(self):
        await self._start_model()
        self.db.commit()
        run_repository = AgentRunRepository(self.session)
        closed = await run_repository.close_running_audit_messages(
            "run-1", execution_status="interrupted"
        )
        self.db.commit()
        self.assertEqual(closed, 1)
        row = self._messages(MODEL_AUDIT_MESSAGE_TYPE)[0]
        self.assertEqual(row.execution_status, "interrupted")
        self.assertIsNotNone(row.finished_at)

    async def test_terminal_close_preserves_observed_finish_time(self):
        self._declare(("call-1", "calculator", {}))
        repository = ToolMessageAuditRepository(self.session)
        await repository.start(
            uid="user-1",
            run_id="run-1",
            request_id="request-1",
            thread_id="thread-1",
            worker_id="worker-1",
            tool_call_id="call-1",
            tool_name="calculator",
            tool_input={},
            sequence=3,
            started_at=datetime.now(UTC),
        )
        self.db.commit()
        observed = datetime(2026, 8, 3, 10, 0, tzinfo=UTC)
        await repository.observe_error(
            uid="user-1",
            run_id="run-1",
            request_id="request-1",
            thread_id="thread-1",
            worker_id="worker-1",
            tool_call_id="call-1",
            error_message="boom",
            finished_at=observed,
            duration_ms=10,
            finished_sequence=5,
        )
        self.db.commit()

        await AgentRunRepository(self.session).close_running_audit_messages(
            "run-1", execution_status="interrupted"
        )
        self.db.commit()
        row = self._messages(TOOL_AUDIT_MESSAGE_TYPE)[0]
        self.assertEqual(row.execution_status, "interrupted")
        self.assertEqual(
            row.finished_at.replace(tzinfo=None), observed.replace(tzinfo=None)
        )

    async def test_next_sequence_ignores_audit_rows(self):
        await self._start_model(sequence=7)
        self.db.commit()
        repository = AgentMessageRepository(self.session)
        self.assertEqual(await repository.next_sequence(1), 1)
        message = await repository._create_message(
            agent_session_id=1, role="user", content="hi"
        )
        self.db.commit()
        self.assertEqual(message.sequence, 1)
        self.assertEqual(message.execution_status, "completed")
        self.assertIsNotNone(message.started_at)


if __name__ == "__main__":
    unittest.main()
