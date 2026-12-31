"""用本地 LangGraph、PostgreSQL 和 Redis 验证 Worker 执行、事件和失联恢复。"""

import asyncio
import json
import multiprocessing
import os
import signal
import tempfile
import unittest
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from arq.worker import RetryJob
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition
from langgraph.runtime import Runtime
from langgraph.types import interrupt
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.configs import config
from backend.infrastructure.database.models import (
    Agent,
    AgentEnvironment,
    AgentInput,
    AgentInputReceipt,
    AgentRun,
    AgentRunExecution,
    AgentSchedule,
    AgentScheduleOccurrence,
    AgentSession,
    AgentSessionRelation,
    AgentTurn,
    Attachment,
    Message,
    MessageAttachment,
    ModelProvider,
    Project,
    Skill,
    SkillAgent,
    ToolCall,
    User,
)
from backend.infrastructure.queue import agent_runs
from backend.infrastructure.storage import close_async_redis_client
from backend.services.agent_service.base_agent import BaseAgent
from backend.services.agent_service.buildin import AGENT_CLASSES
from backend.services.agent_service.event_types import AgentSessionEventType as Event
from backend.services.agent_service.execution import cancellation_cleanup, requests, runner, runs
from backend.services.agent_service.execution.manifest import fingerprint
from backend.services.agent_service.execution.run_creation import RunCreation
from backend.services.agent_service.middlewares.steer_stop_middleware import SteerStopMiddleware
from backend.services.agent_service.repositories import AgentRunRepository
from backend.worker import lease, lifespan
from backend.worker.health import health_key
from backend.worker.jobs import agent_run
from test.support.ask_user import ANSWERS, QUESTIONS, ask_user
from test.support.redis_queue import RedisQueueTestCase
from test.support.schema import create_test_tables, use_postgres_sessions
from test.support.sqlite import chat_provider


def _engine(schema):
    return create_async_engine(config.database_url, connect_args={"server_settings": {"search_path": schema}})


@contextmanager
def worker_runtime(sessions, graph):
    """注册独立的图后端，让 Worker 走正式的会话加载、图执行和检查点保存流程。"""
    class LocalGraph(BaseAgent):
        compiled = graph

        async def get_agent(self, context):
            return self.compiled

        async def _build_agent(self, context, *, tools, chat_model):
            return self.compiled

    settings = config.save_dir, config.sandbox_provider
    with tempfile.TemporaryDirectory() as directory, use_postgres_sessions(sessions):
        config.save_dir, config.sandbox_provider = directory, "cube"
        AGENT_CLASSES["worker-test"] = LocalGraph
        try:
            yield LocalGraph
        finally:
            del AGENT_CLASSES["worker-test"]
            config.save_dir, config.sandbox_provider = settings


def compile_graph(node):
    builder = StateGraph(MessagesState)
    builder.add_node("respond", node)
    builder.add_edge(START, "respond")
    builder.add_edge("respond", END)
    return builder.compile(checkpointer=InMemorySaver())


async def echo(state):
    return {"messages": [AIMessage(content=state["messages"][-1].content)]}


def _run_until_killed(schema, run_id, ready):
    async def run():
        engine = _engine(schema)
        sessions = async_sessionmaker(engine, expire_on_commit=False)

        async def record_action(state):
            async with sessions.begin() as db:
                await db.execute(text("INSERT INTO effects VALUES (1)"))
            ready.set()
            await asyncio.Event().wait()

        try:
            with worker_runtime(sessions, compile_graph(record_action)):
                await agent_run.process_agent_run({"worker_id": "victim"}, run_id)
        finally:
            await engine.dispose()

    asyncio.run(run())


@unittest.skipUnless(os.environ.get("RUN_REQUEST_DISPATCH_TEST") == "1", "需要独立的 PostgreSQL 测试库")
class WorkerRecoveryTest(RedisQueueTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.schema = "worker_recovery_" + uuid4().hex
        engine = _engine(self.schema)
        self.addAsyncCleanup(engine.dispose)

        async def drop():
            async with engine.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA IF EXISTS "{self.schema}" CASCADE'))

        self.addAsyncCleanup(drop)
        async with engine.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{self.schema}"'))
            await conn.run_sync(
                create_test_tables, User, AgentEnvironment, Project, AgentSession, AgentSessionRelation, AgentRun,
                AgentRunExecution, AgentTurn, Message, Agent, ModelProvider, AgentInput, AgentInputReceipt,
                Attachment, MessageAttachment, ToolCall, Skill, SkillAgent,
                AgentSchedule, AgentScheduleOccurrence,
            )
            await conn.execute(text("CREATE TABLE effects (value integer)"))
        self.sessions = async_sessionmaker(engine, expire_on_commit=False)
        self.run_id = self.track_stream(str(uuid4()))
        async with self.sessions.begin() as db:
            self.user = User(uid="u", email="u@example.test", password_hash="unused")
            db.add_all([self.user, chat_provider("model"), Agent(
                slug="agent", backend_id="worker-test", name="Local", internal_only=False, enabled=True,
                agent_config={"model_spec": "test:model"},
            )])
            member = AgentSession(uid="u", thread_id="thread", title="root", agent_id="agent",
                                  config_snapshot={"backend_id": "worker-test", "model_spec": "test:model"})
            db.add(member)
            await db.flush()
            message = Message(agent_session_id=member.id, role="user", content="perform action", message_type="text")
            db.add(message)
            await db.flush()
            run = await RunCreation(db).start_turn(
                member, agent_slug="agent", run_id=self.run_id, request_id="input", trigger_message_id=message.id,
                run_metadata={"config_snapshot": member.config_snapshot},
            )
            message.agent_run_id = run.id
            self.turn_id = run.turn_id
        self.backend = self.enterContext(worker_runtime(self.sessions, compile_graph(self.respond)))

    async def respond(self, state):
        return await self.node(state)

    node = staticmethod(echo)

    async def process(self, run_id=None, **ctx):
        return await agent_run.process_agent_run(ctx, run_id or self.run_id)

    async def saved_run(self, run_id=None):
        async with self.sessions() as db:
            return await db.get(AgentRun, run_id or self.run_id)

    async def attempts(self):
        async with self.sessions() as db:
            return (await db.scalars(select(AgentRunExecution).where(
                AgentRunExecution.run_id == self.run_id,
            ).order_by(AgentRunExecution.execution_no))).all()

    async def queue_input(self, *, policy="enqueue"):
        async with self.sessions() as db:
            return await requests.submit_agent_run_request(
                db=db, current_user=self.user,
                request_input=requests.SubmitAgentRunRequestInput(
                    query="next", agent_id="agent", thread_id="thread", dispatch_policy=policy,
                    request_metadata={"type": "chat", "request_id": "next"},
                ),
            )

    async def test_completion_commits_output_before_dispatch_and_replay_cannot_duplicate_it(self):
        queued = await self.queue_input()
        self.assertEqual(queued.status, "queued")
        await self.process()
        run = await self.saved_run()
        self.assertEqual(run.agent_status, "completed", run.error)
        async with self.sessions() as db:
            message = await db.get(Message, run.output_message_id)
            self.assertEqual((message.agent_run_id, message.content), (run.id, "perform action"))
            successor = (await db.get(AgentInput, "next")).dispatched_run_id
        self.assertIsNotNone(successor)
        await self.assert_jobs(successor)
        before = await self.events(run.id)
        self.assertEqual(before[0]["event_type"], Event.STARTED)
        self.assertEqual(before[-1]["event_type"], Event.COMPLETED)
        self.assertEqual(before[-1]["payload"]["chunk"]["status"], "finished")
        self.assertEqual(await self.process(), {"run_id": run.id, "status": "completed"})
        await self.assert_jobs(successor)
        self.assertEqual(await agent_run.finalize_run(
            run.id, status="failed", worker_id="stale", thread_id="thread",
        ), ("completed", False))
        self.assertEqual(await self.events(run.id), before)
        self.assertEqual(len(await self.attempts()), 1)

    async def test_redelivery_recovers_failed_dispatch_without_repeating_completed_run(self):
        await self.queue_input()
        async with self.sessions.begin() as db:
            await db.execute(text("ALTER TABLE agent_run ADD CONSTRAINT reject_next CHECK (request_id <> 'next')"))
        await self.process()
        self.assertEqual((await self.saved_run()).agent_status, "completed")
        await self.assert_jobs()
        async with self.sessions.begin() as db:
            self.assertEqual((await db.get(AgentInput, "next")).status, "queued")
            await db.execute(text("ALTER TABLE agent_run DROP CONSTRAINT reject_next"))
        await self.process()
        async with self.sessions() as db:
            successor = (await db.get(AgentInput, "next")).dispatched_run_id
        await self.assert_jobs(successor)
        self.assertEqual(len(await self.attempts()), 1)

    async def resume(self, parent_id, request_id, answers, **options):
        async with self.sessions() as db:
            run = await runs.create_resume_agent_run(
                db=db, current_user=self.user, interrupted_run_id=parent_id, agent_id="agent", thread_id="thread",
                request_metadata={"type": "resume", "request_id": request_id, "resume": {"answers": answers}, **options},
            )
        self.track_stream(run.id)
        return run

    async def test_interrupt_persists_before_events_and_resume_consumes_each_checkpoint_once(self):
        async def node(state):
            completed = sum(isinstance(message, ToolMessage) for message in state["messages"])
            if completed >= 2:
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
        self.backend.compiled = builder.compile(checkpointer=InMemorySaver())
        run_id = self.run_id
        jobs = []
        for number in (1, 2):
            await self.process(run_id)
            run = await self.saved_run(run_id)
            self.assertEqual(run.agent_status, "interrupted", run.error)
            frames = await self.events(run.id)
            self.assertEqual([row["event_type"] for row in frames[-2:]], [Event.INTERACTION_REQUIRED, Event.INTERRUPTED])
            self.assertNotIn(Event.COMPLETED, [row["event_type"] for row in frames])
            manifest = run.run_metadata["manifest"]
            self.assertEqual(manifest["resources"]["skills"], [])
            self.assertEqual(manifest["run_type"], "chat" if number == 1 else "resume")
            self.assertEqual(run.run_metadata["manifest_fingerprint"], fingerprint(manifest))
            self.assertNotIn("manifest", json.dumps(frames, default=str))
            self.assertEqual(frames[-2]["payload"]["created_by_run_id"], run.id)
            self.assertEqual(frames[-2]["payload"]["questions"], run.run_metadata["interrupt"]["questions"])
            self.assertEqual(frames[-1]["payload"]["status"], "interrupted")
            async with self.sessions() as db:
                point = (await db.get(AgentTurn, self.turn_id)).waitpoint
            key = f"resume-{number}"
            resume = await self.resume(
                run.id, key, ANSWERS, config_snapshot={"model_spec": "forged:model"}, manifest={"forged": True}, manifest_fingerprint="fake",
            )
            self.assertEqual(resume.run_metadata["config_snapshot"], run.run_metadata["config_snapshot"])
            for field in ("manifest", "manifest_fingerprint"):
                self.assertNotIn(field, resume.run_metadata)
            self.assertEqual((resume.created_by_run_id, resume.run_type, resume.turn_id), (run.id, "resume", self.turn_id))
            self.assertEqual(resume.run_metadata["waitpoint_id"], point["id"])
            self.assertEqual(resume.run_metadata["resume"], {"answers": ANSWERS})
            self.assertIsNone(resume.trigger_message_id)
            async with self.sessions() as db:
                turn = await db.get(AgentTurn, self.turn_id)
                self.assertEqual((turn.status, turn.current_run_id, turn.waitpoint), ("running", resume.id, None))
            self.assertEqual((await self.resume(run.id, key, ANSWERS)).id, resume.id)
            with self.assertRaises(runs.AgentRunConflictError):
                await self.resume(run.id, key, {**ANSWERS, "database": "sqlite"})
            with self.assertRaises(runs.AgentRunConflictError):
                await self.resume(run.id, "different", ANSWERS)
            jobs.append(resume.id)
            await self.assert_jobs(*jobs)
            run_id = resume.id

        await self.process(run_id)
        resumed = await self.saved_run(run_id)
        self.assertEqual(resumed.agent_status, "completed", resumed.error)
        self.assertEqual(resumed.run_metadata["manifest"]["resources"]["skills"], [])
        async with self.sessions() as db:
            self.assertEqual((await db.get(Message, resumed.output_message_id)).content, "完成")
        self.assertEqual((await self.events(run_id))[-1]["event_type"], Event.COMPLETED)
        state = await self.backend.compiled.aget_state({"configurable": {"thread_id": "thread"}})
        self.assertFalse(state.interrupts)
        replies = [m for m in state.values["messages"] if isinstance(m, ToolMessage)]
        self.assertEqual([(m.tool_call_id, json.loads(m.content)) for m in replies], [("ask-1", ANSWERS), ("ask-2", ANSWERS)])

    async def test_run_manifest_is_written_once_under_the_worker_lease(self):
        directory = Path(config.save_dir) / "skills" / "report"
        directory.mkdir(parents=True)
        skill_file = directory / "SKILL.md"
        skill_file.write_text("---\nname: report\ndescription: Generate a report\n---\noriginal body\n")

        async def prepare(owner, **changes):
            async with self.sessions.begin() as db:
                await runner._build_agent_runtime(
                    "agent", self.user, "thread", db, self.run_id, "input", worker_id=owner,
                    config_snapshot={"backend_id": "worker-test", "model_spec": "test:model", "preload_skills": ["report"], **changes},
                )

        await lease.set_run_running(self.run_id, worker_id="first")
        with self.assertRaisesRegex(RuntimeError, "执行归属"):
            await prepare("stale")
        self.assertNotIn("manifest", (await self.saved_run()).run_metadata)
        await prepare("first")
        metadata = (await self.saved_run()).run_metadata
        manifest = metadata["manifest"]
        self.assertEqual(metadata["manifest_fingerprint"], fingerprint(manifest))
        self.assertEqual(manifest["agent"], {"slug": "agent", "backend_id": "worker-test"})
        self.assertEqual(manifest["model"]["spec"], "test:model")
        self.assertEqual(manifest["limits"]["summary_keep_messages"], 10)
        snapshot = manifest["resources"]["skills"]
        self.assertEqual([entry["slug"] for entry in snapshot], ["report"])
        self.assertIn("preload_content_hash", snapshot[0])
        self.assertNotIn("original body", json.dumps(snapshot))
        self.assertTrue(await lease.release_run_for_retry(self.run_id, worker_id="first"))
        await lease.set_run_running(self.run_id, worker_id="retry")
        await prepare("retry")
        for change in (
            {"system_prompt": "changed"},
            {"mcps": ["added"]},
            {"tool_approval_mode": "always_trust"},
        ):
            with self.assertRaisesRegex(RuntimeError, "无法按原快照重试"):
                await prepare("retry", **change)
        with patch.dict(os.environ, AGENT_STACK_CODE_REVISION="new-build"), self.assertRaisesRegex(RuntimeError, "无法按原快照重试"):
            await prepare("retry")
        skill_file.write_text(skill_file.read_text().replace("original body", "changed body"))
        with self.assertRaisesRegex(RuntimeError, "无法按原快照重试"):
            await prepare("retry")
        saved = (await self.saved_run()).run_metadata
        self.assertEqual(saved["manifest"], manifest)
        self.assertEqual(saved["manifest_fingerprint"], metadata["manifest_fingerprint"])

    async def test_incomplete_migrated_manifest_cannot_be_replaced_on_retry(self):
        await lease.set_run_running(self.run_id, worker_id="worker")
        manifest = {"resources": {"skills": []}}
        async with self.sessions.begin() as db:
            run = await db.get(AgentRun, self.run_id)
            run.run_metadata = {**run.run_metadata, "manifest": manifest}
            await db.flush()
            with self.assertRaisesRegex(RuntimeError, "无法按原快照重试"):
                await AgentRunRepository(db).record_run_manifest(
                    self.run_id, worker_id="worker", manifest=manifest, fingerprint=fingerprint(manifest),
                )
        self.assertNotIn("manifest_fingerprint", (await self.saved_run()).run_metadata)

    async def test_resume_runtime_resolves_only_the_owned_session_and_bound_agent(self):
        await lease.set_run_running(self.run_id, worker_id="worker")
        async with self.sessions() as db:
            options = dict(thread_id="thread", db=db, run_type="resume",
                           config_snapshot={"backend_id": "worker-test", "model_spec": "alt:chosen"},
                           run_id=self.run_id, request_id="input", worker_id="worker", created_by_run_id="parent")
            member, agent, graph, context = await runner._build_agent_runtime(None, self.user, **options)
            self.assertEqual((member.uid, agent.slug), (self.user.uid, "agent"))
            self.assertIsInstance(graph, self.backend)
            self.assertEqual((context.provider_id, context.model), ("alt", "chosen"))
            self.assertEqual((context.worker_id, context.created_by_run_id), ("worker", "parent"))
            with self.assertRaisesRegex(ValueError, "未绑定智能体"):
                await runner._build_agent_runtime("other", self.user, **options)
            with self.assertRaisesRegex(ValueError, "当前会话不存在"):
                await runner._build_agent_runtime(None, User(uid="other"), **options)

    async def test_approval_inherits_parent_settings_but_cannot_replay_missing_checkpoint(self):
        async def approve(state):
            interrupt({"action_requests": [{"name": "execute", "args": {"command": "demo"}}]})
            return await echo(state)

        self.node = approve
        await self.process()
        async with self.sessions.begin() as db:
            parent = await db.get(AgentRun, self.run_id)
            self.assertEqual(parent.agent_status, "interrupted", parent.error)
            question = parent.run_metadata["interrupt"]["questions"][0]
            parent.run_metadata = {**parent.run_metadata, "config_snapshot": {
                **parent.run_metadata["config_snapshot"], "tool_approval_mode": "default",
                "skills": ["report"], "preload_skills": [],
            }}
        run = await self.resume(
            self.run_id, "approve", {question["question_id"]: "approve"},
            tool_approval_mode="always_trust", skills=["injected"], preload_skills=["injected"],
        )
        self.assertEqual(run.run_metadata["config_snapshot"]["tool_approval_mode"], "default")
        self.assertEqual(run.run_metadata["config_snapshot"]["model_spec"], "test:model")
        self.assertEqual(run.run_metadata["config_snapshot"]["skills"], ["report"])
        self.assertEqual(run.run_metadata["config_snapshot"]["preload_skills"], [])
        await self.assert_jobs(run.id)
        self.backend.compiled = compile_graph(echo)
        await self.process(run.id)
        saved = await self.saved_run(run.id)
        self.assertEqual((saved.agent_status, saved.error_type), ("failed", "resume_error"), saved.error)
        self.assertIn("checkpoint", saved.error)
        self.assertIsNone(saved.output_message_id)

    async def test_failed_output_transaction_never_publishes_success(self):
        async with self.sessions.begin() as db:
            await db.execute(text("ALTER TABLE message ADD CONSTRAINT reject_output CHECK (role = 'user')"))
        await self.process()
        run = await self.saved_run()
        self.assertEqual((run.agent_status, run.error_type), ("failed", "output_persistence_error"), run.error)
        self.assertIsNone(run.output_message_id)
        events = [frame["event_type"] for frame in await self.events(run.id)]
        self.assertEqual(events[-1], Event.FAILED)
        self.assertNotIn(Event.COMPLETED, events)
        self.assertNotIn(Event.INTERACTION_REQUIRED, events)

    async def test_failure_after_graph_entry_is_never_retried_or_dispatched(self):
        async def failing(state):
            raise ConnectionError("agent disconnected")

        graph = StateGraph(MessagesState)
        graph.add_node("partial", echo)
        graph.add_node("fail", failing)
        graph.add_edge(START, "partial")
        graph.add_edge("partial", "fail")
        self.backend.compiled = graph.compile(checkpointer=InMemorySaver())
        await self.queue_input()
        await self.process()
        run = await self.saved_run()
        self.assertEqual(run.agent_status, "failed")
        self.assertIn("agent disconnected", run.error)
        async with self.sessions() as db:
            partial = await db.get(Message, run.output_message_id)
            self.assertEqual((partial.agent_run_id, partial.content), (run.id, "perform action"))
        self.assertEqual((await self.process())["status"], "failed")
        frames = await self.events(run.id)
        self.assertEqual(frames[-1]["event_type"], Event.FAILED)
        self.assertEqual(frames[-1]["payload"]["chunk"]["status"], "error")
        await self.assert_jobs()
        self.assertEqual([a.status for a in await self.attempts()], ["failed"])

    @unittest.skipUnless(os.name == "posix", "需要 SIGKILL")
    async def test_crash_after_action_waits_for_lease_then_fails_without_replay(self):
        ctx = multiprocessing.get_context("spawn")
        ready = ctx.Event()
        child = ctx.Process(target=_run_until_killed, args=(self.schema, self.run_id, ready))
        child.start()
        try:
            async with asyncio.timeout(90):
                while not ready.is_set():
                    self.assertTrue(child.is_alive(), f"worker exited: {child.exitcode}")
                    await asyncio.sleep(0.1)
        finally:
            if child.is_alive():
                child.kill()
            await asyncio.to_thread(child.join, 10)
        self.assertEqual(child.exitcode, -signal.SIGKILL)
        child.close()

        self.assertEqual(await lease.reconcile_expired_run_leases(), 0)
        self.assertIsNone(await self.process(worker_id="replacement"))
        async with self.sessions.begin() as db:
            run = await db.get(AgentRun, self.run_id)
            self.assertEqual(run.agent_status, "running")
            execution = (await db.scalars(select(AgentRunExecution))).one()
            run.lease_expires_at = execution.lease_expires_at = run.started_at
        self.assertEqual(await lease.reconcile_expired_run_leases(), 1)
        self.assertEqual(await lease.reconcile_expired_run_leases(), 0)
        self.assertEqual(await lease.recover_unclaimed_pending_runs(), 0)
        result = await self.process(worker_id="duplicate")
        self.assertEqual(result["status"], "failed")
        async with self.sessions() as db:
            self.assertEqual([a.status for a in await self.attempts()], ["lease_expired"])
            self.assertEqual((await db.get(AgentTurn, self.turn_id)).status, "failed")
            self.assertEqual(await db.scalar(text("SELECT count(*) FROM effects")), 1)

    @contextmanager
    def redis_outage(self):
        previous = config.redis_url
        config.redis_url = f"unix:///tmp/missing-{uuid4().hex}.sock"
        try:
            yield
        finally:
            config.redis_url = previous

    async def test_redelivery_with_reset_job_try_still_exhausts_durable_retry_budget(self):
        from redis.exceptions import ConnectionError as RedisConnectionError

        with self.redis_outage():
            for _ in range(lease.WORKER_MAX_TRIES - 1):
                with self.assertRaises(RetryJob):
                    await self.process(job_try=1)
                current = await self.saved_run()
                self.assertEqual(current.agent_status, "pending")
                self.assertIsNone(current.worker_id)
            with self.assertRaises(RedisConnectionError):
                await self.process(job_try=1)
        attempts = await self.attempts()
        self.assertEqual([a.status for a in attempts], ["retry_released", "retry_released", "failed"])
        self.assertEqual(len({a.worker_id for a in attempts}), lease.WORKER_MAX_TRIES)
        async with self.sessions() as db:
            self.assertEqual((await db.get(AgentTurn, self.turn_id)).status, "failed")

    async def test_initial_publication_failure_can_retry_but_executes_the_graph_once(self):
        with self.redis_outage(), self.assertRaises(RetryJob):
            await self.process(worker_id="first")
        await close_async_redis_client()
        self.assertEqual(await self.events(self.run_id), [])
        await self.process(worker_id="second", job_try=2)
        attempts = await self.attempts()
        self.assertEqual([a.status for a in attempts], ["retry_released", "completed"])
        self.assertNotEqual(attempts[0].worker_id, attempts[1].worker_id)
        frames = await self.events(self.run_id)
        self.assertEqual(sum(event["event_type"] == Event.STARTED for event in frames), 1)

    async def test_cancel_wins_interrupt_race_and_removes_the_redis_signal(self):
        await lease.set_run_running(self.run_id, worker_id="owner")
        async with self.sessions.begin() as db:
            await AgentRunRepository(db).request_cancel(self.run_id)
        await agent_runs.publish_agent_run_cancel_signal(self.run_id)
        result = await agent_run.finalize_run(
            self.run_id, status="interrupted", thread_id="thread", worker_id="owner",
            payload={"name": "ask_user", "question": "private question"},
        )
        self.assertEqual(result, ("cancelled", True))
        frame, = await self.events(self.run_id)
        self.assertEqual((frame["event_type"], frame["payload"]), (Event.CANCELLED, {"status": "cancelled"}))
        self.assertFalse(await self.pool.exists(agent_runs.agent_run_cancel_key(self.run_id)))
        self.assertEqual(await cancellation_cleanup.reconcile_checkpoints(), 1)
        self.assertEqual(await cancellation_cleanup.reconcile_checkpoints(), 0)
        async with self.sessions() as db:
            self.assertEqual((await db.get(AgentTurn, self.turn_id)).status, "cancelled")
            self.assertFalse(await AgentRunRepository(db).has_pending_cleanup("thread"))

    async def test_stopping_an_active_graph_respects_cancel_timeout_and_lease_ownership(self):
        self.addCleanup(setattr, config, "arq_job_timeout_seconds", config.arq_job_timeout_seconds)
        for cause in ("cancel", "shutdown", "reassigned", "timeout"):
            with self.subTest(cause=cause):
                run_id = await self.another_run(cause)
                started = asyncio.Event()

                async def wait(state):
                    started.set()
                    await asyncio.Event().wait()

                self.node = wait
                if cause == "timeout":
                    config.arq_job_timeout_seconds = 2
                async with asyncio.timeout(15):
                    task = asyncio.create_task(self.process(run_id))
                    try:
                        await started.wait()
                        if cause == "cancel":
                            async with self.sessions.begin() as db:
                                await AgentRunRepository(db).request_cancel(run_id)
                            await agent_runs.publish_agent_run_cancel_signal(run_id)
                        elif cause == "reassigned":
                            owner = (await self.saved_run(run_id)).worker_id
                            self.assertTrue(await lease.release_run_for_retry(run_id, worker_id=owner))
                            await lease.set_run_running(run_id, worker_id="replacement")
                            task.cancel()
                        elif cause == "shutdown":
                            task.cancel()
                        result = await task
                    finally:
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                run = await self.saved_run(run_id)
                last = (await self.events(run_id))[-1]["event_type"]
                if cause == "reassigned":
                    self.assertIsNone(result)
                    self.assertEqual((run.agent_status, run.worker_id), ("running", "replacement"))
                    self.assertNotIn(last, (Event.FAILED, Event.CANCELLED))
                elif cause == "cancel":
                    self.assertEqual((run.agent_status, last), ("cancelled", Event.CANCELLED))
                else:
                    error = "ExecutionTimeout" if cause == "timeout" else "WorkerShutdownError"
                    self.assertEqual((run.agent_status, run.error_type, last), ("failed", error, Event.FAILED))

    async def test_invalid_input_and_missing_user_are_permanent_preparation_failures(self):
        cases = (("missing", "LookupError"), ("user", "LookupError"), ("empty", "ValueError"))
        for reason, error in cases:
            with self.subTest(reason=reason):
                run_id = await self.another_run(reason)
                async with self.sessions.begin() as db:
                    run = await db.get(AgentRun, run_id)
                    if reason == "missing":
                        run.trigger_message_id = -1
                    elif reason == "user":
                        run.uid = "unknown"
                        (await db.get(AgentSession, run.agent_session_id)).uid = "unknown"
                    else:
                        (await db.get(Message, run.trigger_message_id)).content = ""
                if reason == "empty":
                    with self.assertRaisesRegex(ValueError, "输入不能为空"):
                        await self.process(run_id)
                else:
                    await self.process(run_id)
                run = await self.saved_run(run_id)
                self.assertEqual((run.agent_status, run.error_type), ("failed", error))
                self.assertEqual(await self.events(run_id), [])

    async def another_run(self, thread_id, **fields):
        async with self.sessions.begin() as db:
            member = AgentSession(uid="u", thread_id=thread_id, title=thread_id, agent_id="agent",
                                  config_snapshot={"backend_id": "worker-test", "model_spec": "test:model"}, **fields)
            db.add(member)
            await db.flush()
            message = Message(agent_session_id=member.id, role="user", content=thread_id)
            db.add(message)
            await db.flush()
            run = await RunCreation(db).start_turn(
                member, agent_slug="agent", request_id=thread_id, trigger_message_id=message.id,
                run_metadata={"config_snapshot": member.config_snapshot},
            )
            message.agent_run_id = run.id
            return self.track_stream(run.id)

    async def test_concurrent_runs_use_distinct_owners_and_keep_streams_separate(self):
        second = await self.another_run("other")
        ctx = {"worker_id": "shared", "job_try": 1}
        await asyncio.gather(*(agent_run.process_agent_run(ctx, key) for key in (self.run_id, second)))
        self.assertEqual(ctx, {"worker_id": "shared", "job_try": 1})
        async with self.sessions() as db:
            attempts = (await db.scalars(select(AgentRunExecution))).all()
            self.assertEqual(len({row.worker_id for row in attempts}), 2)
            self.assertTrue(all(row.worker_id.startswith("shared:") for row in attempts))
        for run_id, thread_id in ((self.run_id, "thread"), (second, "other")):
            frames = await self.events(run_id)
            self.assertEqual(frames[-1]["event_type"], Event.COMPLETED)
            self.assertEqual({event["thread_id"] for event in frames}, {thread_id})

    async def test_lease_is_checked_after_waiting_for_the_row_lock(self):
        await lease.set_run_running(self.run_id, worker_id="owner")
        async with asyncio.timeout(10), self.sessions() as worker:
            pid = await worker.scalar(text("SELECT pg_backend_pid()"))
            repo = AgentRunRepository(worker)
            async with asyncio.TaskGroup() as tasks:
                async with self.sessions.begin() as blocker:
                    run = await blocker.get(AgentRun, self.run_id, with_for_update=True)
                    renewal = tasks.create_task(repo.renew_lease(self.run_id, worker_id="owner"))
                    waiting = text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))")
                    while not await blocker.scalar(waiting, {"pid": pid}):
                        await asyncio.sleep(0.01)
                    # 持锁事务在续租请求发出之后、释放行锁之前让租约到期。
                    attempt = (await blocker.scalars(select(AgentRunExecution))).one()
                    run.lease_expires_at = attempt.lease_expires_at = datetime.now(UTC)
            self.assertFalse(renewal.result())
            terminal = await repo.set_agent_terminal(self.run_id, worker_id="owner", status="failed")
            self.assertFalse(terminal.changed)
            self.assertFalse(await repo.release_for_retry(self.run_id, worker_id="owner"))
            await worker.commit()
        self.assertEqual((await self.saved_run()).agent_status, "running")

    async def test_shutdown_during_preparation_distinguishes_retry_from_durable_cancel(self):
        # 认领已提交，读取输入在 PostgreSQL 表锁上等待。此时取消 Worker。
        for cancel in (False, True):
            with self.subTest(cancel=cancel):
                async with asyncio.timeout(10):
                    async with self.sessions.begin() as blocker:
                        await blocker.execute(text("LOCK TABLE message IN ACCESS EXCLUSIVE MODE"))
                        task = asyncio.create_task(self.process())
                        while (await self.saved_run()).agent_status != "running":
                            if task.done():
                                self.fail(f"认领前退出 {task.result()}")
                            await asyncio.sleep(0.01)
                        if cancel:
                            async with self.sessions.begin() as db:
                                await AgentRunRepository(db).request_cancel(self.run_id)
                        task.cancel()
                    if cancel:
                        self.assertEqual(await task, ("cancelled", True))
                    else:
                        with self.assertRaises(asyncio.CancelledError):
                            await task
                        self.assertEqual((await self.saved_run()).agent_status, "pending")
        self.assertEqual([row.status for row in await self.attempts()], ["retry_released", "cancelled"])
        self.assertEqual(await self.events(self.run_id), [])
        self.assertEqual((await self.saved_run()).agent_status, "cancelled")
        self.assertEqual(await cancellation_cleanup.reconcile_checkpoints(), 1)
        self.assertEqual(await cancellation_cleanup.reconcile_checkpoints(), 0)

    async def test_committed_cancel_survives_event_publication_and_signal_cleanup_failure(self):
        await lease.set_run_running(self.run_id, worker_id="owner")
        with self.redis_outage():
            result = await agent_run.finalize_run(
                self.run_id, status="cancelled", thread_id="thread", worker_id="owner",
            )
        self.assertEqual(result, ("cancelled", True))
        self.assertEqual((await self.saved_run()).agent_status, "cancelled")
        await close_async_redis_client()
        self.assertEqual(await self.events(self.run_id), [])

    async def test_pre_stream_cancellation_does_not_publish_or_restart(self):
        async with self.sessions.begin() as db:
            (await db.get(AgentRun, self.run_id)).agent_status = "cancel_requested"
        await agent_runs.publish_agent_run_cancel_signal(self.run_id)
        await self.process(job_try=2)
        self.assertEqual((await self.process())["status"], "cancelled")
        self.assertFalse(await self.pool.exists(agent_runs.agent_run_cancel_key(self.run_id)))
        self.assertEqual(await self.events(self.run_id), [])
        self.assertEqual([a.status for a in await self.attempts()], ["cancelled"])

    async def test_steer_publishes_yield_instead_of_completion_and_enqueues_successor(self):
        middleware = SteerStopMiddleware()

        @tool
        async def finish_work() -> str:
            """完成当前工具。"""
            return "done"

        async def start(state, runtime: Runtime):
            self.assertIsNone(await middleware.abefore_model(state, runtime))
            await self.queue_input(policy="steer")
            call = {"name": finish_work.name, "args": {}, "id": "call-1"}
            return {"messages": [AIMessage(content="working", tool_calls=[call])]}

        async def after_model(state, runtime: Runtime):
            return END if await middleware.aafter_model(state, runtime) else "tools"

        async def before_next_model(state, runtime: Runtime):
            plain = {"messages": [AIMessage(content="done")]}
            self.assertEqual(await middleware.aafter_model(plain, runtime), {"jump_to": "end"})
            self.assertEqual(await middleware.abefore_model(state, runtime), {"jump_to": "end"})
            return {}

        graph = StateGraph(MessagesState)
        graph.add_node("start_work", start)
        graph.add_node("tools", ToolNode([finish_work]))
        graph.add_node("check", before_next_model)
        graph.add_edge(START, "start_work")
        graph.add_conditional_edges("start_work", after_model)
        graph.add_edge("tools", "check")
        graph.add_edge("check", END)
        self.backend.compiled = graph.compile(checkpointer=InMemorySaver())
        await self.process()
        snapshot = await self.backend.compiled.aget_state({"configurable": {"thread_id": "thread"}})
        call, result = snapshot.values["messages"][-2:]
        self.assertIsInstance(result, ToolMessage)
        self.assertEqual((result.tool_call_id, result.content), (call.tool_calls[0]["id"], "done"))
        run = await self.saved_run()
        self.assertEqual(run.agent_status, "yielded", run.error)
        next_id = run.run_metadata["next_run_id"]
        self.assertEqual((await self.saved_run(next_id)).turn_id, self.turn_id)
        await self.assert_jobs(next_id)
        frames = await self.events(run.id)
        self.assertEqual(frames[-1]["event_type"], Event.YIELDED)
        self.assertEqual(frames[-1]["payload"]["next_run_id"], next_id)
        self.assertNotIn(Event.COMPLETED, [row["event_type"] for row in frames])

    async def test_suspension_wakes_deferred_member_without_dispatching_user_queue(self):
        child = await self.another_run("child", tree_root_thread_id="thread")
        async with self.sessions.begin() as db:
            member = await db.get(AgentRun, child)
            member.run_metadata = {**member.run_metadata, "cooperation_deferred_at": "waiting-since"}
        await lease.set_run_running(self.run_id, worker_id="owner")
        await self.queue_input()
        await lease.suspend_for_turns(self.run_id, "owner", [
            {"id": "wait", "turn_ids": [member.turn_id], "mode": "all"},
        ])
        await self.assert_jobs(f"{child}:wake:slot:waiting-since")
        async with self.sessions() as db:
            self.assertEqual((await db.get(AgentInput, "next")).status, "queued")
            self.assertEqual((await db.get(AgentRun, self.run_id)).agent_status, "interrupted")

    async def test_reconciliation_isolates_failed_transactions_and_only_refreshes_health_after_recovery(self):
        self.addAsyncCleanup(self.pool.delete, health_key())
        bad = await self.another_run("fault")
        good = await self.another_run("expired")
        for key in (bad, good):
            await lease.set_run_running(key, worker_id="old")
        async with self.sessions.begin() as db:
            await db.execute(text("UPDATE agent_run SET lease_expires_at = started_at WHERE worker_id = 'old'"))
            await db.execute(text("UPDATE agent_run_execution SET lease_expires_at = started_at"))
            await db.execute(text(
                "ALTER TABLE agent_run ADD CONSTRAINT reject_reconcile "
                "CHECK (thread_id <> 'fault' OR agent_status <> 'failed')"
            ))
        # 两个待补投任务都经历失败，恢复后同一批任务都可入队。
        extra = await self.another_run("pending")
        async with self.unavailable_queue():
            with self.assertRaisesRegex(RuntimeError, "补投失败 2 条"):
                await lease.recover_unclaimed_pending_runs()
        self.assertFalse(await lifespan.reconcile_once(self.pool))
        self.assertEqual((await self.saved_run(bad)).agent_status, "running")
        self.assertEqual((await self.saved_run(good)).agent_status, "failed")
        jobs = await self.pool.zrange(self.queue, 0, -1)
        self.assertCountEqual(jobs, [f"run:{key}".encode() for key in (self.run_id, extra)])
        self.assertFalse(await self.pool.exists(health_key()))
        async with self.sessions.begin() as db:
            await db.execute(text("ALTER TABLE agent_run DROP CONSTRAINT reject_reconcile"))
        self.addCleanup(setattr, lifespan, "RECONCILE_SECONDS", lifespan.RECONCILE_SECONDS)
        lifespan.RECONCILE_SECONDS = 0.05
        reaper = asyncio.create_task(lifespan._run_lease_reaper(self.pool))
        try:
            async with asyncio.timeout(10):
                while not await self.pool.exists(health_key()):
                    if reaper.done():
                        self.fail(f"回收任务提前结束 {reaper.result()}")
                    await asyncio.sleep(0.01)
        finally:
            reaper.cancel()
            await asyncio.gather(reaper, return_exceptions=True)
        self.assertEqual((await self.saved_run(bad)).agent_status, "failed")
        self.assertEqual(await self.pool.get(health_key()), b"ok")
        self.assertGreater(await self.pool.ttl(health_key()), 0)
