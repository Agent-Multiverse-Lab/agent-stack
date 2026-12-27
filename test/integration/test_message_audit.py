"""消息审计：Model/Tool 生命周期、单调耗时与普通历史隔离。"""

import unittest
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest import mock

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.infrastructure.database.models import (
    MODEL_AUDIT_MESSAGE_TYPE,
    TOOL_AUDIT_MESSAGE_TYPE,
    AgentRun,
    AgentRunExecution,
    AgentSession,
    AgentTurn,
    Message,
    ToolCall,
    User,
)
from backend.services.agent_service.event_types import AgentSessionEventType as EventType
from backend.services.agent_service.execution import message_audit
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

    async def test_non_lifecycle_events_do_not_open_transactions(self):
        collector = _collector()
        with mock.patch.object(message_audit.postgres_manager, "get_async_session_context") as session:
            for payload in (
                GraphEvent(EventType.STATE_UPDATED, {}),
                ModelEvent(EventType.OUTPUT_TEXT_DELTA, delta="before start"),
                ToolEvent(EventType.TOOL_OUTPUT_DELTA, "call-1", delta="pending"),
                AgentCheckpoint(SimpleNamespace(values={})),
            ):
                await collector.consume(AgentStreamMessage(payload, seq=1, timestamp=1))
            session.assert_not_called()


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


class _RecordingCollector:
    """记录被审计器消费的参数，用于验证流式分发边界。"""

    def __init__(self) -> None:
        self.calls: list[AgentStreamMessage] = []

    async def consume(self, event: AgentStreamMessage) -> None:
        self.calls.append(event)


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


def _message_event(text, **source):
    message = {"event": "content-block-delta", "index": 0, "delta": {"type": "text-delta", "text": text}}
    return {
        "method": "messages",
        "seq": source.get("seq"),
        "params": {
            "data": (message, {"run_id": "model-run-1"}),
            "namespace": ["child"],
            "timestamp": source.get("timestamp"),
        },
    }


class StreamAuditWiringTest(unittest.IsolatedAsyncioTestCase):
    async def test_model_lifecycle_needs_complete_envelope(self):
        audit = _RecordingCollector()
        chunks = await _collect_chunks(
            [
                _message_event("a", seq=6),
                _message_event("b", seq=7, timestamp=1_777_000_123_456),
            ],
            audit=audit,
        )
        self.assertEqual(len(audit.calls), 1)
        message = audit.calls[0]
        self.assertEqual(message.payload.delta, "b")
        self.assertEqual((message.namespace, message.seq, message.timestamp), (("child",), 7, 1_777_000_123_456))
        self.assertEqual(chunks[1]["type"], "agent.session.turn.output_text.delta")
        self.assertEqual((chunks[1]["namespace"], chunks[1]["seq"], chunks[1]["timestamp"]), (["child"], 7, 1_777_000_123_456))
        self.assertEqual([chunk["delta"] for chunk in chunks], ["a", "b"])

    async def test_tool_lifecycle_needs_protocol_seq(self):
        audit = _RecordingCollector()
        data = {"event": "tool-started", "tool_call_id": "call-2"}
        chunks = await _collect_chunks(
            [
                {"method": "tools", "params": {"data": {"event": "tool-started", "tool_call_id": "call-1"}}},
                {"method": "tools", "seq": 3, "params": {"timestamp": 1_777_000_200_000, "data": data}},
                {"method": "tasks", "seq": 4, "params": {"timestamp": 1_777_000_200_001, "data": {"id": "task"}}},
            ],
            audit=audit,
        )
        self.assertEqual(len(audit.calls), 1)
        self.assertEqual(audit.calls[0].payload.tool_call_id, "call-2")
        self.assertEqual(chunks[1]["type"], "agent.session.turn.tool.started")
        self.assertEqual(chunks[1]["tool_call_id"], "call-2")
        self.assertEqual(chunks[2]["type"], "agent.session.turn.task.updated")

    async def test_without_collectors_stream_still_yields_chunks(self):
        chunks = await _collect_chunks([
            {"method": "values", "params": {"data": {"todos": []}}},
            _message_event("OK", seq=8, timestamp=1_777_000_123_789),
        ])
        self.assertEqual([chunk["type"] for chunk in chunks], [EventType.STATE_UPDATED, EventType.OUTPUT_TEXT_DELTA])
        self.assertEqual(chunks[1]["delta"], "OK")


class _AsyncSessionAdapter:
    """把同步 Session 适配成仓储期望的 AsyncSession 最小接口。"""

    def __init__(self, session: Session):
        self.session = session

    async def execute(self, statement):
        return self.session.execute(statement)

    async def flush(self):
        self.session.flush()

    def add(self, instance):
        self.session.add(instance)

    async def refresh(self, instance):
        self.session.refresh(instance)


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
                ToolCall.__table__,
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
        self.session = _AsyncSessionAdapter(self.db)

    def _messages(self, message_type: str | None = None):
        statement = select(Message).where(Message.agent_run_id == "run-1")
        if message_type is not None:
            statement = statement.where(Message.message_type == message_type)
        return list(self.db.execute(statement).scalars().all())

    async def test_one_collector_audits_interleaved_model_and_tools(self):
        collector = _collector()
        transactions = []

        @asynccontextmanager
        async def session_context():
            transactions.append(True)
            yield self.session
            self.db.commit()

        metadata = {"run_id": "langchain-model-run-1"}
        start = {"event": "message-start", "id": "lc_run--1", "metadata": {"provider": "openai"}}
        usage = {"input_tokens": 8, "output_tokens": 2, "total_tokens": 10}
        finish = {"event": "message-finish", "usage": usage, "metadata": {"model_name": "deterministic-chat"}}
        tool = {"tool_call_id": "call-1", "tool_name": "calculator"}
        block = {"type": "tool_call", "id": "call-1", "name": "calculator", "args": {"a": 1}}
        payloads = [
            ModelEvent.from_message(start, metadata),
            ToolEvent.from_data({"event": "tool-started", **tool, "input": {"a": 1}}),
            ModelEvent(EventType.REASONING_DELTA, metadata, delta="Check."),
            ModelEvent(EventType.OUTPUT_TEXT_DELTA, metadata, delta="hello"),
            ModelEvent(EventType.TOOL_CALL_ADDED, metadata, block=block),
            ToolEvent.from_data({"event": "tool-finished", **tool, "output": {"content": "3"}}),
            ModelEvent.from_message(finish, metadata),
            ToolEvent.from_data({
                "event": "tool-result", "tool_call_id": "blocked",
                "output": {"name": "calculator", "status": "error", "content": "denied"},
            }),
        ]
        timestamp = 1_777_000_123_456

        async def source():
            for seq, payload in enumerate(payloads, 7):
                yield AgentStreamMessage(payload, namespace=("model:abc",), seq=seq, timestamp=timestamp + seq - 7)

        with (
            mock.patch.object(message_audit.postgres_manager, "get_async_session_context", session_context),
            mock.patch.object(message_audit, "monotonic", side_effect=[100.0, 100.05, 100.30, 100.321]),
        ):
            stream = process_agent_stream(source(), thread_id="thread-1", result=AgentStreamResult(), audit=collector)
            chunks = [chunk async for chunk in stream]

        self.assertEqual(len(transactions), 5)
        self.assertEqual(collector.last_model_operation_id, "lc_run--1")
        self.assertEqual(chunks[-1]["type"], EventType.TOOL_RESULT)
        model, executed, blocked = sorted(self._messages(), key=lambda row: row.sequence)
        self.assertEqual((model.sequence, executed.sequence, blocked.sequence), (7, 8, 14))
        self.assertEqual((model.content, model.duration_ms, model.usage), ("hello", 321, usage))
        self.assertEqual(model.started_at.replace(tzinfo=UTC), datetime.fromtimestamp(timestamp / 1000, UTC))
        self.assertEqual(model.msg_metadata["model_run_id"], metadata["run_id"])
        self.assertEqual(model.msg_metadata["namespace"], ["model:abc"])
        self.assertEqual(model.msg_metadata["reasoning_content"], "Check.")
        self.assertEqual(model.msg_metadata["content"], [block])
        self.assertEqual(model.msg_metadata["tool_calls"], [block])
        self.assertEqual(model.msg_metadata["finished_sequence"], 13)
        self.assertEqual(model.msg_metadata["start_metadata"], start["metadata"])
        self.assertEqual(model.msg_metadata["finish_metadata"], finish["metadata"])
        self.assertEqual((executed.content, executed.duration_ms), ("3", 250))
        self.assertEqual(executed.msg_metadata["finished_sequence"], 12)
        self.assertEqual((blocked.content, blocked.execution_status), ("denied", "failed"))
        self.assertIsNone(blocked.duration_ms)
        self.assertIsNone(blocked.started_at)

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

    async def test_resume_wait_reuses_only_the_checkpointed_tool_call(self):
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
            **owner, output={"content": "ok"}, content="ok", finished_at=datetime.now(UTC),
            duration_ms=None, finished_sequence=3,
        )
        self.db.commit()
        self.assertEqual(len(self._messages(TOOL_AUDIT_MESSAGE_TYPE)), 1)
        self.assertEqual(resumed.execution_status, "completed")
        with self.assertRaisesRegex(ValueError, "重复 Tool start"):
            await repo.start(**start, sequence=2)

    async def test_unstarted_tool_has_only_one_result_and_no_duration(self):
        repo = ToolMessageAuditRepository(self.session)
        owner = dict(
            uid="user-1", run_id="run-1", request_id="request-1", thread_id="thread-1",
            worker_id="worker-1", tool_call_id="blocked",
        )
        kwargs = dict(
            output={"name": "search", "status": "error", "content": "blocked"},
            content="blocked", error_message="blocked", finished_at=datetime.now(UTC),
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
            await repo.record_unstarted_result(**owner, **{**kwargs, "content": "other"})
        with self.assertRaisesRegex(ValueError, "缺少对应的 start"):
            await repo.complete(
                **{**owner, "tool_call_id": "unknown"}, output={}, content="",
                finished_at=datetime.now(UTC), duration_ms=None, finished_sequence=9,
            )

    async def test_tool_audit_lifecycle_and_failure(self):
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
            content="3",
            finished_at=datetime.now(UTC),
            duration_ms=250,
            finished_sequence=4,
        )
        self.db.commit()
        row = self._messages(TOOL_AUDIT_MESSAGE_TYPE)[0]
        self.assertEqual(row.role, "tool")
        self.assertEqual(row.execution_status, "completed")
        self.assertEqual(row.content, "3")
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
        repository = ToolMessageAuditRepository(self.session)
        await repository.start(
            uid="user-1", run_id="run-1", request_id="request-1", thread_id="thread-1", worker_id="worker-1",
            tool_call_id="call-1", tool_name="read_file", tool_input={"path": "a"},
            sequence=1, started_at=datetime.now(UTC),
        )
        self.db.commit()
        await repository.fail(
            uid="user-1", run_id="run-1", request_id="request-1", thread_id="thread-1", worker_id="worker-1",
            tool_call_id="call-1", output={"content": "denied", "status": "error"}, content="denied",
            error_message="denied", finished_at=datetime.now(UTC), duration_ms=10, finished_sequence=2,
        )
        self.db.commit()
        agent_sessions = AgentMessageRepository(self.session)
        history = await agent_sessions.list_messages(agent_session_id=1, limit=10)
        self.assertEqual([(m.message_type, m.execution_status, m.content) for m in history], [
            ("tool_audit", "failed", "denied"),
        ])
        self.assertEqual(await agent_sessions.list_tool_audit_ids(agent_session_id=1), {"call-1"})

    async def test_latest_agent_tasks_are_updated_and_cleared_in_same_row(self):
        agent_sessions = AgentMessageRepository(self.session)
        run = self.db.get(AgentRun, "run-1")
        first = await agent_sessions.save_agent_state(run=run, state={"agent_todo": [
            {"content": "Read", "status": "pending"},
        ]})
        updated = await agent_sessions.save_agent_state(run=run, state={"agent_todo": [
            {"content": "Read", "status": "completed"},
        ]})
        self.assertEqual(first.id, updated.id)
        self.assertEqual(updated.msg_metadata["agent_state"]["agent_todo"][0]["status"], "completed")
        await agent_sessions.save_agent_state(run=run, state={"agent_todo": []})
        self.assertEqual(updated.msg_metadata["agent_state"]["agent_todo"], [])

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
