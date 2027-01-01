"""从模型流到公开历史，验证复用工具编号与审批恢复。"""

import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from langchain.agents import create_agent
from langchain.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.orm import Session

from backend.infrastructure.database.models import AgentSession, AnswerFeedback, Message
from backend.services.agent_service import BaseAgent
from backend.services.agent_service.base_context import BaseContext
from backend.services.agent_service.execution import runner
from backend.services.agent_service.execution.input_messages import build_agent_input_msg
from backend.services.agent_service.execution.run_creation import RunCreation
from backend.services.agent_service.execution.turns import TurnService
from backend.services.agent_service.middlewares.tool_approval import create_tool_approval_middleware
from backend.services.agent_service.middlewares.tool_lifecycle import ToolLifecycleMiddleware
from backend.services.agent_service.repositories import AgentRunRepository
from backend.services.agent_service.sessions.public_items import list_session_items
from backend.services.extension_service.tools.builtin.ask_user import ask_user
from backend.services.model_service.model_provider.chat import build_chat_model
from test.support.chat_replay import replay_server
from test.support.schema import use_postgres_sessions
from test.support.sqlite import AsyncSessionAdapter, SQLiteChatTestCase


def _call(call_id, name, **args):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def _reply(body):
    last = body["messages"][-1]
    if last["role"] != "user":
        return {"content": "完成"}
    if last["content"] == "batch":
        return {"tool_calls": [
            _call("exec-1", "execute", command="first"),
            _call("exec-2", "execute", command="second"),
        ]}
    return {"tool_calls": [_call("functions.lookup:0", "lookup", value=last["content"])]}


class ToolResultIsolationTest(SQLiteChatTestCase):
    def setUp(self):
        super().setUp()
        engine = self.session.get_bind()
        AnswerFeedback.__table__.create(engine, checkfirst=True)

        @asynccontextmanager
        async def sessions():
            with Session(engine, expire_on_commit=False) as session:
                yield AsyncSessionAdapter(session)

        self.enterContext(use_postgres_sessions(sessions))
        self.server = self.enterContext(replay_server())
        self.server.reply = _reply
        self.model = build_chat_model(protocol="openai_compatible", model_id="offline", base_url=self.server.url, api_key="test")
        self.executed = []

        @tool
        def lookup(value: str) -> str:
            """返回指定值。"""
            return f"answer-{value}"

        @tool
        def execute(command: str) -> str:
            """记录已批准的操作。"""
            self.executed.append(command)
            return f"executed-{command}"

        self.agent = BaseAgent()
        self.tools = [lookup, execute, ask_user]
        self._configure_agent()

    def _configure_agent(self, *, lifecycle=True):
        middleware = [create_tool_approval_middleware(BaseContext())]
        if lifecycle:
            middleware.append(ToolLifecycleMiddleware())
        graph = create_agent(
            model=self.model, tools=self.tools, checkpointer=InMemorySaver(), context_schema=BaseContext,
            middleware=middleware,
        )
        self.agent.get_agent = AsyncMock(return_value=graph)

    def _reply_with_calls(self, *calls):
        replies = iter({"tool_calls": [call]} for call in calls)
        self.server.reply = lambda body: next(replies, {"content": "完成"})

    def _thread(self, number):
        thread = AgentSession(
            id=number, uid=f"user-{number}", thread_id=f"thread-{number}", agent_id="leader", title="test",
        )
        self.session.add(thread)
        self.session.commit()
        return thread

    async def _start(self, thread, query):
        message = Message(agent_session_id=thread.id, role="user", content=query)
        self.session.add(message)
        self.session.flush()
        run = await RunCreation(self.db).start_turn(
            thread, agent_slug="leader", run_id=f"run-{query}", request_id=f"request-{query}",
            trigger_message_id=message.id,
            run_metadata={"config_snapshot": {"backend_id": "leader-backend", "model_spec": "test:initial"}},
        )
        message.agent_run_id = run.id
        return await self._stream(thread, run, query=query)

    async def _stream(self, thread, run, *, query=None, answers=None):
        await AgentRunRepository(self.db).set_running(run.id, worker_id="worker")
        self.session.commit()
        context = BaseContext(uid=thread.uid, thread_id=thread.thread_id, run_id=run.id, request_id=run.request_id)
        metadata = {
            **run.run_metadata, "run_id": run.id, "request_id": run.request_id, "agent_slug": thread.agent_id,
            "uid": thread.uid, "thread_id": thread.thread_id, "worker_id": "worker", "run_type": run.run_type,
            "created_by_run_id": run.created_by_run_id, "trigger_message_id": run.trigger_message_id,
        }
        kwargs = {
            "thread_id": thread.thread_id, "runtime_metadata": metadata,
            "current_user": SimpleNamespace(uid=thread.uid), "db": self.db,
        }
        runtime = thread, SimpleNamespace(slug=thread.agent_id), self.agent, context
        with (
            patch.object(runner, "_build_agent_runtime", return_value=runtime),
            patch.object(runner, "with_langfuse_config", return_value={}),
        ):
            if answers is None:
                stream = runner.stream_agent_response(
                    agent_slug=thread.agent_id, thread_input_message=build_agent_input_msg(query=query), **kwargs,
                )
            else:
                stream = runner.resume_agent_response(resume_input=answers, **kwargs)
            events = [event async for event in stream]
        self.session.expire_all()
        self.assertIn(run.agent_status, ("completed", "interrupted"), events[-1:])
        run.runtime_cleanup_pending = False
        self.session.commit()
        return run

    def _audits(self, run):
        return self.session.query(Message).filter_by(agent_run_id=run.id, message_type="tool_audit").all()

    async def test_reused_call_id_isolated_across_users_and_turns(self):
        first, second = self._thread(1), self._thread(2)
        runs = [await self._start(first, "one"), await self._start(second, "two"), await self._start(first, "three")]
        for run, value in zip(runs, ("one", "two", "three"), strict=True):
            audit, = self._audits(run)
            self.assertEqual((audit.operation_id, audit.content), ("functions.lookup:0", ""))
            self.assertEqual(audit.msg_metadata["output"]["content"], f"answer-{value}")
            source = self.session.get(Message, audit.msg_metadata["source_model_message_id"])
            self.assertEqual(source.agent_run_id, run.id)
            self.assertEqual(source.msg_metadata["tool_calls"][0]["args"], {"value": value})
        for thread, values in ((first, ["one", "three"]), (second, ["two"])):
            page = await list_session_items(self.db, thread, message_limit=50)
            tools = [message for message in page["messages"] if message["role"] == "tool"]
            expected = [f"answer-{value}" for value in values]
            self.assertEqual([message["content"] for message in tools], expected)
            calls = [call for message in page["messages"] for call in message["tool_calls"]]
            self.assertEqual([call["output"]["content"] for call in calls], expected)
            self.assertEqual([call["args"]["value"] for call in calls], values)

    async def _resume(self, thread, parent, *choices):
        self.assertEqual(parent.agent_status, "interrupted")
        questions = parent.run_metadata["interrupt"]["questions"]
        answers = {q["question_id"]: choice for q, choice in zip(questions, choices, strict=True)}
        child, created = await TurnService(self.db).resume_turn(
            uid=thread.uid, thread_id=thread.thread_id, agent_id=thread.agent_id, interrupted_run_id=parent.id,
            request_id="answer", run_metadata={"resume": {"answers": answers}},
        )
        self.assertTrue(created)
        return await self._stream(thread, child, answers=answers)

    async def test_rejected_call_id_can_be_reused_by_a_new_model_message(self):
        self._reply_with_calls(
            _call("call_0", "execute", command="skip"),
            _call("call_0", "lookup", value="next"),
        )
        thread = self._thread(1)
        parent = await self._start(thread, "reuse")
        child = await self._resume(thread, parent, "reject")
        self.assertEqual(child.agent_status, "completed")
        self.assertEqual(self.session.get(Message, child.output_message_id).content, "完成")
        self.assertEqual(self.executed, [])
        rejected, executed = sorted(self._audits(child), key=lambda row: row.msg_metadata["tool_name"])
        for row, run, name in ((rejected, parent, "execute"), (executed, child, "lookup")):
            self.assertEqual(row.operation_id, "call_0")
            source = self.session.get(Message, row.msg_metadata["source_model_message_id"])
            self.assertEqual(source.agent_run_id, run.id)
            declaration, = source.msg_metadata["tool_calls"]
            self.assertEqual((declaration["id"], declaration["name"]), ("call_0", name))
        self.assertEqual(rejected.execution_status, "failed")
        self.assertIsNone(rejected.started_at)
        self.assertEqual(rejected.msg_metadata["output"]["status"], "error")
        self.assertEqual(executed.execution_status, "completed")
        self.assertEqual(executed.msg_metadata["output"]["content"], "answer-next")

    async def test_resume_replays_only_the_question_that_reused_an_earlier_call_id(self):
        question = {"question_id": "continue", "question": "继续吗？", "options": [{"label": "继续", "value": "yes"}]}
        self._reply_with_calls(
            _call("call_0", "lookup", value="before"),
            _call("call_0", "ask_user", questions=[question]),
            _call("call_0", "lookup", value="after"),
        )
        thread = self._thread(1)
        parent = await self._start(thread, "question")
        child = await self._resume(thread, parent, "yes")
        self.assertEqual(child.agent_status, "completed")
        before, waiting, resumed, after = sorted(self._audits(parent) + self._audits(child), key=lambda row: row.id)
        self.assertEqual([row.execution_status for row in (before, waiting, resumed, after)],
                         ["completed", "interrupted", "completed", "completed"])
        sources = [row.msg_metadata["source_model_message_id"] for row in (before, waiting, resumed, after)]
        self.assertEqual(sources[1], sources[2])
        self.assertEqual(len(set(sources)), 3)
        self.assertEqual(before.msg_metadata["output"]["content"], "answer-before")
        self.assertIn("yes", resumed.msg_metadata["output"]["content"])
        self.assertEqual(after.msg_metadata["output"]["content"], "answer-after")

    async def test_rejection_precedes_answer_across_single_message_pages(self):
        self._reply_with_calls(_call("call_0", "execute", command="skip"))
        thread = self._thread(1)
        parent = await self._start(thread, "reject")
        child = await self._resume(thread, parent, "reject")
        rejected, = self._audits(child)
        first = await list_session_items(self.db, thread, turn_id=child.turn_id, message_limit=1)
        answer, = first["messages"]
        self.assertEqual((answer["message_id"], answer["content"]), (child.output_message_id, "完成"))
        self.assertEqual(first["next_before_message_id"], answer["message_id"])
        second = await list_session_items(
            self.db, thread, turn_id=child.turn_id, message_limit=1, before_message_id=first["next_before_message_id"],
        )
        tool, = second["messages"]
        self.assertEqual((tool["message_id"], tool["role"]), (rejected.id, "tool"))
        self.assertEqual(tool["tool_calls"][0]["status"], "error")

    async def test_unmanaged_tool_error_is_settled_before_next_approval(self):
        self._configure_agent(lifecycle=False)
        self._reply_with_calls(
            _call("invalid", "lookup", wrong="value"),
            _call("pending", "execute", command="wait"),
        )
        run = await self._start(self._thread(1), "invalid-then-approval")
        self.assertEqual(run.agent_status, "interrupted")
        question, = run.run_metadata["interrupt"]["questions"]
        self.assertEqual(question["tool_name"], "execute")
        self.assertEqual(self.executed, [])
        failed, = self._audits(run)
        self.assertEqual((failed.operation_id, failed.execution_status), ("invalid", "failed"))
        output = failed.msg_metadata["output"]
        self.assertEqual((output["tool_call_id"], output["status"]), ("invalid", "error"))
        self.assertIn("lookup", output["content"])
        self.assertIn("wrong", output["content"])
        self.assertNotIn("awaiting_run_terminal", failed.msg_metadata)

    async def test_mixed_approval_binds_both_results_to_interrupted_model(self):
        thread = self._thread(1)
        parent = await self._start(thread, "batch")
        self.assertEqual(self._audits(parent), [])
        child = await self._resume(thread, parent, "approve", "reject")
        self.assertEqual(self.executed, ["first"])
        results = {message.operation_id: message for message in self._audits(child)}
        self.assertEqual(set(results), {"exec-1", "exec-2"})
        self.assertEqual(results["exec-1"].execution_status, "completed")
        self.assertEqual(results["exec-2"].execution_status, "failed")
        self.assertIsNone(results["exec-2"].started_at)
        source_ids = {message.msg_metadata["source_model_message_id"] for message in results.values()}
        self.assertEqual(len(source_ids), 1)
        self.assertEqual(self.session.get(Message, source_ids.pop()).agent_run_id, parent.id)
