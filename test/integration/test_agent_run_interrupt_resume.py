"""多问题 Resume 的请求、Service、checkpoint 和 Worker 接线验证。"""

import asyncio
import copy
import json
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, Mock, patch

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition
from langgraph.types import StateSnapshot

from backend.api.router.public_v1.agents.schemas import InteractionRequired, ResumeEvent
from backend.services.agent_service.base_context import BaseContext
from backend.services.agent_service.event_types import AgentSessionEventType as EventType
from backend.services.agent_service.execution import runs as agent_run_service
from backend.services.agent_service.execution.waitpoints import build_agent_interrupt_message
from backend.services.agent_service.stream_message import AgentCheckpoint, AgentStreamMessage, ModelEvent
from test.support.ask_user import ask_user

QUESTIONS = [
    {"question_id": "database", "question": "请选择数据库", "options": [
        {"label": "PostgreSQL", "value": "postgresql"}, {"label": "SQLite", "value": "sqlite"}]},
    {"question_id": "environment", "question": "请选择环境", "options": [
        {"label": "本地部署", "value": "local"}, {"label": "云端部署", "value": "cloud"}]},
]
ANSWERS = {"database": "postgresql", "environment": "local"}


class InterruptMessageTest(unittest.TestCase):
    def test_single_question_reaches_message(self):
        question = QUESTIONS[0]
        for payload in (
            {"questions": question},
            SimpleNamespace(value={"questions": question}),
            SimpleNamespace(questions=question),
        ):
            with self.subTest(payload=payload):
                message = build_agent_interrupt_message(payload, thread_id="thread-1", run_id="parent-run")
                self.assertEqual(message["questions"], [question])

    def test_missing_or_empty_questions_use_default(self):
        for payload in ({}, {"questions": []}, SimpleNamespace()):
            with self.subTest(payload=payload):
                message = build_agent_interrupt_message(payload, thread_id="thread-1", run_id="parent-run")
                self.assertEqual([q["question_id"] for q in message["questions"]], ["continue_confirmation"])

    def test_explicit_null_questions_raise(self):
        for payload in ({"questions": None}, SimpleNamespace(questions=None)):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                build_agent_interrupt_message(payload, thread_id="thread-1", run_id="parent-run")


class ResumeRepository:
    def __init__(self):
        self.parent = SimpleNamespace(
            id="parent-run", uid="user-1", thread_id="thread-1", agent_session_id=7,
            agent_id="LeaderAgent", agent_status="interrupted",
            run_metadata={"model_spec": "parent:model", "interrupt": {"name": "ask_user", "questions": copy.deepcopy(QUESTIONS)}},
        )
        self.existing = None
        self.active_run = None
        self.create_arguments = None

    async def get_user_run(self, **values):
        return self.parent if values["uid"] == self.parent.uid else None

    async def lock_user_run(self, **_values):
        return self.parent

    async def get_resume_child(self, _created_by_run_id):
        return self.existing

    async def get_latest_active_for_thread(self, **_values):
        return self.active_run

    async def create_run(self, **values):
        self.create_arguments = values
        return SimpleNamespace(id=values["run_id"], **{key: value for key, value in values.items() if key != "run_id"})


class ResumeRequestTest(unittest.TestCase):
    def test_answers_request_and_thread_response(self):
        request = ResumeEvent(
            type="agent.session.input.resume", turn_id="one", waitpoint_id="question", expected_run_id="parent-run",
            response={"type": "answer", "answers": ANSWERS},
        )
        self.assertEqual(request.response.answers, ANSWERS)
        response = InteractionRequired(name="ask_user", created_by_run_id="parent-run", questions=QUESTIONS)
        self.assertEqual(response.model_dump()["questions"], QUESTIONS)


class ResumeServiceTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.repo = ResumeRepository()
        self.repo.parent.turn_id = "turn-1"
        self.turn = SimpleNamespace(
            id="turn-1", agent_session_id=7, status="waiting", current_run_id="parent-run", finished_at=None,
            waitpoint={"kind": "human", "id": "point-1", "run_id": "parent-run"},
        )
        self.enterContext(patch("backend.services.agent_service.execution.turns.AgentRunRepository", return_value=self.repo))
        self.cleanup = self.enterContext(patch("backend.services.agent_service.execution.turns.has_pending_cleanup", AsyncMock(return_value=False)))
        self.enterContext(patch("backend.services.agent_service.execution.turns.AgentTurnRepository.lock_turn", AsyncMock(return_value=self.turn)))
        self.agent_session_repo = SimpleNamespace(
            get_agent_session_by_thread_id_for_user=AsyncMock(
                return_value=SimpleNamespace(id=7, thread_id="thread-1", uid="user-1", agent_id="LeaderAgent")
            )
        )
        self.db = SimpleNamespace(commit=AsyncMock(), flush=AsyncMock())
        self.enqueue = AsyncMock()
        self.agent_session_repo_patch = patch(
            "backend.services.agent_service.execution.turns.AgentSessionRepository", return_value=self.agent_session_repo,
        )
        self.enqueue_patch = patch.object(agent_run_service, "enqueue_agent_run", self.enqueue)
        self.agent_session_repo_patch.start()
        self.enqueue_patch.start()
        self.addCleanup(self.agent_session_repo_patch.stop)
        self.addCleanup(self.enqueue_patch.stop)

    async def submit(self, answers=None, uid="user-1", thread_id="thread-1", request_id="request-1", agent_id="LeaderAgent"):
        return await agent_run_service.create_resume_agent_run(
            db=self.db, current_user=SimpleNamespace(uid=uid), interrupted_run_id="parent-run",
            agent_id=agent_id, thread_id=thread_id,
            request_metadata={"type": "resume", "request_id": request_id,
                              "resume": {"answers": ANSWERS if answers is None else answers}},
        )

    async def test_resume_rejects_a_pending_resource_cleanup(self):
        self.cleanup.return_value = True
        with self.assertRaisesRegex(agent_run_service.AgentRunConflictError, "清理上一执行段"):
            await self.submit()
        self.enqueue.assert_not_awaited()

    async def test_new_run_preserves_parent_identity_and_model(self):
        run = await self.submit()
        created = self.repo.create_arguments
        self.assertNotEqual(run.id, "parent-run")
        self.assertEqual(created["created_by_run_id"], "parent-run")
        self.assertEqual(created["run_type"], "resume")
        self.assertEqual(created["turn_id"], "turn-1")
        self.assertEqual(self.turn.status, "running")
        self.assertEqual(self.turn.current_run_id, run.id)
        self.assertIsNone(self.turn.waitpoint)
        self.assertEqual(created["run_metadata"]["waitpoint_id"], "point-1")
        self.assertIsNone(created["trigger_message_id"])
        self.assertEqual(created["run_metadata"]["resume"], {"answers": ANSWERS})
        self.assertEqual(created["run_metadata"]["model_spec"], "parent:model")
        self.assertEqual(self.repo.parent.agent_status, "interrupted")
        self.enqueue.assert_awaited_once_with(run.id)

    async def test_approval_requires_current_owner_and_never_accepts_mode_override(self):
        interrupt = build_agent_interrupt_message({
            "action_requests": [{"name": "execute", "args": {"command": "demo"}}],
        }, thread_id="thread-1", run_id="parent-run")
        self.repo.parent.run_metadata.update(interrupt=interrupt, tool_approval_mode="default")
        answers = {interrupt["questions"][0]["question_id"]: "approve"}
        with self.assertRaises(LookupError):
            await self.submit(answers, uid="other")
        with self.assertRaises(ValueError):
            await self.submit({next(iter(answers)): "edit"})
        self.enqueue.assert_not_awaited()
        await agent_run_service.create_resume_agent_run(
            db=self.db, current_user=SimpleNamespace(uid="user-1"), interrupted_run_id="parent-run",
            agent_id="LeaderAgent", thread_id="thread-1",
            request_metadata={"type": "resume", "resume": {"answers": answers}, "tool_approval_mode": "always_trust"},
        )
        self.assertEqual(self.repo.create_arguments["run_metadata"]["tool_approval_mode"], "default")

    async def test_stale_waitpoint_cannot_resume_a_different_segment(self):
        self.turn.waitpoint["run_id"] = "old-run"
        with self.assertRaisesRegex(agent_run_service.AgentRunConflictError, "等待点"):
            await self.submit()
        self.enqueue.assert_not_awaited()

    async def test_resume_keeps_parent_skill_selection_and_discards_overrides(self):
        self.repo.parent.run_metadata.update(skills=["report"], preload_skills=[])
        await agent_run_service.create_resume_agent_run(
            db=self.db, current_user=SimpleNamespace(uid="user-1"), interrupted_run_id="parent-run",
            agent_id="LeaderAgent", thread_id="thread-1",
            request_metadata={
                "type": "resume", "resume": {"answers": ANSWERS},
                "skills": ["injected"], "preload_skills": ["injected"],
            },
        )
        metadata = self.repo.create_arguments["run_metadata"]
        self.assertEqual(metadata["skills"], ["report"])
        self.assertEqual(metadata["preload_skills"], [])

    async def test_absent_parent_model_does_not_accept_request_model(self):
        self.repo.parent.run_metadata.pop("model_spec")
        with self.assertRaisesRegex(ValueError, "父 Run 缺少模型配置"):
            await self.submit()
        self.assertIsNone(self.repo.create_arguments)

    async def test_resume_rejects_model_overrides(self):
        for override in (
            {"model_spec": "injected:model"},
            {"request_metadata": {"type": "resume", "model": "injected:model"}},
            {"request_metadata": {"type": "resume", "model_spec": "injected:model"}},
        ):
            values = {
                "db": self.db,
                "current_user": SimpleNamespace(uid="user-1"),
                "interrupted_run_id": "parent-run",
                "agent_id": "LeaderAgent",
                "thread_id": "thread-1",
                "request_metadata": {"type": "resume", "resume": {"answers": ANSWERS}},
                **override,
            }
            with self.subTest(override=override), self.assertRaisesRegex(ValueError, "不能指定模型"):
                await agent_run_service.create_resume_agent_run(**values)
        self.assertIsNone(self.repo.create_arguments)
        self.enqueue.assert_not_awaited()

    async def test_resume_endpoint_rejects_chat_type(self):
        with self.assertRaisesRegex(ValueError, "request_metadata.type"):
            await agent_run_service.create_resume_agent_run(
                db=self.db, current_user=SimpleNamespace(uid="user-1"), interrupted_run_id="parent-run",
                agent_id="LeaderAgent", thread_id="thread-1", request_metadata={"type": "chat"},
            )
        self.assertIsNone(self.repo.create_arguments)
        self.enqueue.assert_not_awaited()

    async def test_missing_extra_and_invalid_answers(self):
        for answers in ({}, {"database": "postgresql"}, {**ANSWERS, "extra": "x"},
                        {**ANSWERS, "database": "PostgreSQL"}, {**ANSWERS, "database": " postgresql "}):
            with self.subTest(answers=answers), self.assertRaises(ValueError):
                await self.submit(answers)
        self.enqueue.assert_not_awaited()

    async def test_invalid_parent_questions(self):
        for questions in ([], [QUESTIONS[0], QUESTIONS[0]], [None],
                          [{**QUESTIONS[0], "options": ["postgresql"]}]):
            self.repo.parent.run_metadata["interrupt"]["questions"] = questions
            with self.subTest(questions=questions), self.assertRaises(ValueError):
                await self.submit()

    async def test_ownership_thread_and_status(self):
        with self.assertRaises(LookupError):
            await self.submit(uid="another-user")
        with self.assertRaises(agent_run_service.AgentRunConflictError):
            await self.submit(thread_id="another-thread")
        with self.assertRaises(agent_run_service.AgentRunConflictError):
            await self.submit(agent_id="another-agent")
        self.repo.parent.agent_status = "completed"
        with self.assertRaises(agent_run_service.AgentRunConflictError):
            await self.submit()

    async def test_idempotency_compares_answers(self):
        self.repo.existing = SimpleNamespace(id="resume-run", request_id="request-1",
                                             run_metadata={"resume": {"answers": ANSWERS}})
        self.assertIs(await self.submit(), self.repo.existing)
        with self.assertRaises(agent_run_service.AgentRunConflictError):
            await self.submit({**ANSWERS, "database": "sqlite"})
        with self.assertRaises(agent_run_service.AgentRunConflictError):
            await self.submit(request_id="request-2")
        self.enqueue.assert_not_awaited()

    async def test_active_run_conflicts_for_new_resume_but_allows_idempotent_retry(self):
        self.repo.active_run = SimpleNamespace(id="active-run", agent_status="running")
        with self.assertRaisesRegex(agent_run_service.AgentRunConflictError, "正在执行"):
            await self.submit()
        self.assertIsNone(self.repo.create_arguments)

        self.repo.existing = SimpleNamespace(
            id="resume-run",
            request_id="request-1",
            run_metadata={"resume": {"answers": ANSWERS}},
        )
        self.assertIs(await self.submit(), self.repo.existing)
        self.enqueue.assert_not_awaited()


class FixtureAgent:
    agent_context = BaseContext

    def __init__(self, graph):
        self.graph = graph
        self.command = None

    async def get_agent(self, _context):
        return self.graph

    async def stream_message_by_resume(self, command, runtime_context, **_kwargs):
        self.command = command
        config = {"configurable": {"thread_id": runtime_context.thread_id, "uid": runtime_context.uid}}
        await self.graph.ainvoke(command, config)
        yield AgentStreamMessage(ModelEvent(EventType.MODEL_STARTED, message_id="resume-output"))
        yield AgentStreamMessage(ModelEvent(EventType.OUTPUT_TEXT_DELTA, delta="已继续"))
        self.final_snapshot = await self.graph.aget_state(config)
        yield AgentStreamMessage(AgentCheckpoint(self.final_snapshot))


class ResumeStreamTest(unittest.IsolatedAsyncioTestCase):
    async def graph(self, rounds=1):
        async def node(state):
            completed = sum(isinstance(message, ToolMessage) for message in state["messages"])
            if completed >= rounds:
                return {"messages": [AIMessage(content="完成")]}
            return {"messages": [AIMessage(content="", tool_calls=[{
                "name": ask_user.name, "args": {"questions": QUESTIONS},
                "id": f"ask-{completed + 1}", "type": "tool_call"}])]}
        builder = StateGraph(MessagesState)
        builder.add_node("agent", node)
        builder.add_node("tools", ToolNode([ask_user]))
        builder.add_edge(START, "agent")
        builder.add_conditional_edges("agent", tools_condition, {"tools": "tools", "__end__": END})
        builder.add_edge("tools", "agent")
        graph = builder.compile(checkpointer=InMemorySaver())
        await graph.ainvoke({"messages": [HumanMessage(content="开始")]}, self.config)
        return graph

    async def asyncSetUp(self):
        from backend.services.agent_service.execution import runner as thread_service

        self.enterContext(patch.object(thread_service.SkillService, "prepare_for_run", AsyncMock(return_value=SimpleNamespace(root="/skills/run"))))
        self.config = {"configurable": {"thread_id": "thread-1", "uid": "user-1"}}
        self.saved = AsyncMock(return_value=None)
        self.agent_session = SimpleNamespace(
            agent_session_metadata={}, uid="user-1", thread_id="thread-1", deleted_at=None,
        )
        p = patch.object(thread_service, "save_message_from_langgraph_state", self.saved)
        p.start()
        self.addCleanup(p.stop)

    async def consume(self, agent, *, build_error=None, **overrides):
        from backend.services.agent_service.execution import runner as thread_service

        values = dict(resume_input=ANSWERS, thread_id="thread-1",
                      runtime_metadata={"uid": "user-1", "thread_id": "thread-1", "agent_slug": "research", "model_spec": "dashscope:qwen3.8-max", "worker_id": "owner-1", "run_id": "resume-run", "request_id": "request-1"},
                      current_user=SimpleNamespace(uid="user-1"), db=SimpleNamespace())
        values.update(overrides)
        runtime = values["runtime_metadata"]
        context = BaseContext.from_run(
            uid=values["current_user"].uid, thread_id=values["thread_id"],
            model_spec=runtime["model_spec"], run_id=runtime["run_id"], request_id=runtime["request_id"],
        )
        @asynccontextmanager
        async def session():
            yield SimpleNamespace(commit=AsyncMock(), rollback=AsyncMock())

        with (
            patch.object(
                thread_service, "_build_agent_runtime",
                AsyncMock(
                    return_value=(self.agent_session, SimpleNamespace(slug="LeaderAgent"), agent, context),
                    side_effect=build_error,
                ),
            ) as get_agent,
            patch.object(thread_service.postgres_manager, "get_async_session_context", session),
        ):
            chunks = [chunk async for chunk in thread_service.resume_agent_response(**values)]
        if agent is not None:
            self.assertEqual(get_agent.await_args.kwargs["run_type"], "resume")
            self.assertEqual(get_agent.await_args.kwargs["agent_slug"], "research")
        return chunks

    async def test_real_checkpoint_resumes_all_answers(self):
        graph = await self.graph()
        agent = FixtureAgent(graph)
        chunks = await self.consume(agent)
        self.assertEqual(chunks[-1]["status"], "finished")
        self.assertIs(agent.command.resume, ANSWERS)
        state = agent.final_snapshot
        self.assertIs(self.saved.await_args.kwargs["checkpoint"], state)
        self.assertFalse(state.interrupts)
        result = next(message for message in state.values["messages"] if isinstance(message, ToolMessage))
        self.assertEqual(result.tool_call_id, "ask-1")
        self.assertEqual(json.loads(result.content), ANSWERS)
        self.saved.assert_awaited_once()
        self.assertEqual(self.saved.await_args.kwargs["run_id"], "resume-run")

    async def test_again_interrupt_uses_unchanged_handler(self):
        graph = await self.graph(rounds=2)
        chunks = await self.consume(FixtureAgent(graph))
        self.assertEqual(chunks[-1]["status"], "ask_human")
        self.assertEqual(chunks[-1]["pending_interrupt"]["questions"], QUESTIONS)
        self.assertEqual(chunks[-1]["pending_interrupt"]["run_id"], "resume-run")
        self.assertNotIn(EventType.COMPLETED, [chunk["type"] for chunk in chunks])
        self.saved.assert_awaited_once()

    async def test_missing_checkpoint_fails_without_replay(self):
        agent = FixtureAgent(SimpleNamespace(aget_state=AsyncMock(return_value=SimpleNamespace(tasks=()))))
        chunks = await self.consume(agent)
        self.assertEqual(chunks[-1]["status"], "error")
        self.assertIn("checkpoint", chunks[-1]["error"])
        self.assertIsNone(agent.command)
        self.saved.assert_awaited_once()

    async def test_initialization_failure_uses_error_chunk(self):
        chunks = await self.consume(None, build_error=LookupError("thread missing"))
        self.assertEqual(chunks, [dict(request_id="request-1", type=EventType.FAILED, thread_id="thread-1",
                                      status="error",
                                      error="Error during resume: thread missing",
                                      error_type="resume_error")])

    async def test_save_failure_reports_output_persistence_error(self):
        from backend.services.agent_service.execution import runner as thread_service

        graph = await self.graph()
        self.saved.side_effect = RuntimeError("checkpoint save failed")
        @asynccontextmanager
        async def session():
            yield SimpleNamespace(commit=AsyncMock(), rollback=AsyncMock())
        with patch.object(thread_service.postgres_manager, "get_async_session_context", session), patch.object(
            thread_service, "save_partial_message", AsyncMock()
        ) as partial:
            chunks = await self.consume(FixtureAgent(graph))
        self.assertEqual(chunks[-1]["status"], "error")
        self.assertEqual(chunks[-1]["error"], "最终输出持久化或绑定失败")
        self.assertEqual(chunks[-1]["error_type"], "output_persistence_error")
        # 终态落库失败属于显式失败，不追加部分输出消息。
        partial.assert_not_awaited()


class NormalStreamFinalizationTest(unittest.IsolatedAsyncioTestCase):
    async def consume(self, interrupted, save_error=None):
        from backend.services.agent_service.execution import runner as thread_service

        self.enterContext(patch.object(thread_service.SkillService, "prepare_for_run", AsyncMock(return_value=SimpleNamespace(root="/skills/run"))))
        order = []
        snapshot = StateSnapshot(
            values={}, next=(), config={}, metadata=None, created_at=None,
            parent_config=None, tasks=(), interrupts=(),
        )

        async def events(*_args, **_kwargs):
            yield AgentStreamMessage(AgentCheckpoint(snapshot))

        async def handler(**kwargs):
            self.assertIs(kwargs["checkpoint"], snapshot)
            order.append("detect")
            if interrupted:
                yield kwargs["chunk_iterator"](
                    status="ask_human", pending_interrupt={"questions": QUESTIONS},
                )
        async def save(**_kwargs):
            order.append("save")
            if save_error:
                raise save_error
        graph = SimpleNamespace(aget_state=AsyncMock(return_value=SimpleNamespace()))
        agent = SimpleNamespace(
            agent_context=BaseContext,
            get_agent=AsyncMock(return_value=graph),
            stream_messages_with_event=events,
        )
        agent_session = SimpleNamespace(
            agent_session_metadata={}, uid="user-1", thread_id="thread-1", deleted_at=None,
        )
        context = BaseContext.from_run(
            uid="user-1", thread_id="thread-1", run_id="parent-run", request_id="request-1",
            model_spec="dashscope:qwen3.8-max",
        )
        with patch.object(
            thread_service, "_build_agent_runtime",
            AsyncMock(return_value=(agent_session, SimpleNamespace(slug="LeaderAgent"), agent, context)),
        ), patch.object(thread_service, "check_agent_interrupt_handler", handler), patch.object(
            thread_service, "save_message_from_langgraph_state", side_effect=save
        ) as saved, patch("backend.services.agent_service.execution.checkpoint_messages._resolve_interrupt_state") as resolve:
            chunks = []
            async for chunk in thread_service.stream_agent_response(
                agent_slug="LeaderAgent", thread_id="thread-1",
                runtime_metadata={"model_spec": "dashscope:qwen3.8-max", "worker_id": "owner-1", "run_id": "parent-run", "request_id": "request-1"},
                thread_input_message=SimpleNamespace(
                    content="开始",
                    image_content=None,
                    msg_type="text",
                    msg_metadata={"attachment_file_ids": []},
                    langchain_msg=HumanMessage(content="开始"),
                ),
                current_user=SimpleNamespace(uid="user-1"), db=SimpleNamespace(),
            ):
                chunks.append(chunk)
                order.append(chunks[-1]["status"])
        saved.assert_awaited_once()
        self.assertIs(saved.await_args.kwargs["checkpoint"], snapshot)
        graph.aget_state.assert_not_awaited()
        self.assertEqual(resolve.call_count, 0)
        self.assertEqual(len(saved.await_args.kwargs["interrupt_chunks"]), int(interrupted))
        return chunks, order

    async def test_interrupt_is_emitted_after_checkpoint_save(self):
        chunks, order = await self.consume(True)
        self.assertEqual(order, ["detect", "save", "ask_human"])
        self.assertEqual([chunk["status"] for chunk in chunks], ["ask_human"])

    async def test_normal_finish_follows_save(self):
        _, order = await self.consume(False)
        self.assertEqual(order, ["detect", "save", "finished"])

    async def test_interrupt_save_failure_emits_only_error(self):
        chunks, order = await self.consume(True, RuntimeError("save failed"))
        self.assertEqual(order, ["detect", "save", "error"])
        self.assertEqual([chunk["status"] for chunk in chunks], ["error"])
        self.assertEqual(chunks[0]["error"], "最终输出持久化或绑定失败")
        self.assertEqual(chunks[0]["error_type"], "output_persistence_error")


class ResumeWorkerTest(unittest.IsolatedAsyncioTestCase):
    async def run_stream(self, chunks, cancelled=False):
        from backend.worker.jobs import agent_run as worker_job

        run = SimpleNamespace(agent_status="pending", uid="user-1", agent_id="LeaderAgent",
                              request_id="request-1", thread_id="thread-1", run_type="resume",
                              trigger_message_id=None, created_by_run_id="parent-run",
                              run_metadata={"resume": {"answers": ANSWERS}})
        @asynccontextmanager
        async def session():
            yield SimpleNamespace(commit=AsyncMock(), rollback=AsyncMock())
        async def stream(**kwargs):
            self.assertIs(kwargs["resume_input"], ANSWERS)
            self.assertNotIn("agent_slug", kwargs)
            for chunk in chunks:
                yield {"thread_id": "thread-1", **chunk}
        async def wait_cancel():
            await asyncio.Event().wait()
        controller = SimpleNamespace(start=Mock(), close=AsyncMock(), is_cancelled=AsyncMock(return_value=cancelled),
                                     wait_cancel_signal=wait_cancel)
        finalize = AsyncMock(wraps=worker_job.finalize_run)
        persist = AsyncMock(side_effect=lambda *args, **kwargs: (kwargs["status"], kwargs["status"] != "interrupted"))
        patches = {
            "_get_agent_run": AsyncMock(return_value=run), "_get_user": AsyncMock(return_value=SimpleNamespace(uid="user-1")),
            "_get_agent_input_msg": AsyncMock(side_effect=AssertionError("Resume must not load HumanMessage")),
            "set_run_running": AsyncMock(return_value=SimpleNamespace(agent_status="running")),
            "AgentRunController": Mock(return_value=controller), "resume_agent_response": stream,
            "set_run_terminal": persist, "clear_agent_run_cancel_signal": AsyncMock(),
            "finalize_run": finalize, "write_stream_event": AsyncMock(), "write_end_stream_event": AsyncMock(),
        }
        with patch.multiple(worker_job, **patches), patch.object(worker_job.postgres_manager, "get_async_session_context", session):
            await worker_job.process_agent_run({"worker_id": "worker-test"}, "resume-run")
        controller.close.assert_awaited_once()
        return finalize, patches["write_end_stream_event"]

    async def test_handler_chunk_routes_to_existing_terminal(self):
        payload = {"name": "ask_user", "questions": QUESTIONS}
        finalize, end = await self.run_stream([{"status": "ask_human", "pending_interrupt": payload}])
        finalize.assert_awaited_once_with("resume-run", worker_id=ANY, thread_id="thread-1", status="interrupted", payload=payload, settlement=None)
        end.assert_awaited_once_with("resume-run", {**payload, "status": "interrupted"}, "thread-1")

    async def test_empty_stream_is_failed_and_cancellation_is_awaited(self):
        finalize, _ = await self.run_stream([])
        self.assertEqual(finalize.await_args.kwargs["status"], "failed")
        finalize, _ = await self.run_stream([], cancelled=True)
        self.assertEqual(finalize.await_args.kwargs["status"], "cancelled")


if __name__ == "__main__":
    unittest.main()
