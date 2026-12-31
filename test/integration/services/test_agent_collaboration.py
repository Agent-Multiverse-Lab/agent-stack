"""真实 PostgreSQL 行锁、LangGraph ToolNode 与检查点，单并发队列测试使用真实 Redis 和 ARQ。"""

import asyncio
import json
import os
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode
from langgraph.types import Command
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.configs import config
from backend.infrastructure.database import postgres_manager
from backend.infrastructure.database.models import (
    Agent,
    AgentEnvironment,
    AgentInput,
    AgentRun,
    AgentRunExecution,
    AgentSession,
    AgentSessionRelation,
    AgentTurn,
    CooperationEvent,
    Message,
    Project,
    ToolCall,
    User,
)
from backend.services.agent_service.base_context import BaseContext
from backend.services.agent_service.collaboration import dispatch as collaboration_service
from backend.services.agent_service.execution import runs as run_service
from backend.services.agent_service.execution import scheduler
from backend.services.agent_service.execution.run_creation import RunCreation
from backend.services.agent_service.execution.runner import check_agent_interrupt_handler
from backend.services.agent_service.models.docker_sandbox import DockerSandbox
from backend.services.agent_service.repositories import AgentRunRepository, AgentTurnRepository
from backend.services.agent_service.repositories.cooperation_settings import save_cooperation_limits
from backend.services.extension_service.tools.builtin.collaboration import COLLABORATION_TOOLS
from backend.worker import lease
from test.support.sandbox_cleanup import release_empty_sandboxes
from test.support.schema import create_test_tables


@unittest.skipUnless(os.environ.get("RUN_REQUEST_DISPATCH_TEST") == "1", "需要独立的 PostgreSQL 测试库")
class CollaborationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        schema = "test_collab_" + uuid4().hex
        engine = create_async_engine(config.database_url, connect_args={"server_settings": {"search_path": schema}})
        self.addAsyncCleanup(engine.dispose)

        async def cleanup():
            async with engine.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))

        self.addAsyncCleanup(cleanup)
        async with engine.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            await conn.run_sync(
                create_test_tables,
                User,
                AgentEnvironment,
                Project,
                AgentSession,
                AgentSessionRelation,
                AgentTurn,
                AgentRun,
                AgentRunExecution,
                DockerSandbox,
                AgentInput,
                Message,
                ToolCall,
                Agent,
            )
        sessions = async_sessionmaker(engine, expire_on_commit=False)

        @asynccontextmanager
        async def session():
            async with sessions() as db:
                yield db
                await db.commit()

        self.session = session
        self.enterContext(patch.object(postgres_manager, "get_async_session_context", session))
        self.enterContext(
            patch.object(
                collaboration_service,
                "get_enabled_model",
                AsyncMock(return_value=SimpleNamespace(model_ref="test:model")),
            )
        )
        self.enqueue = self.enterContext(patch.object(scheduler, "enqueue_agent_run", AsyncMock()))
        self.enterContext(patch.object(run_service, "enqueue_agent_run", AsyncMock()))
        self.enterContext(patch.object(run_service, "publish_agent_run_cancel_signal", AsyncMock()))
        self.wake = self.enterContext(patch.object(lease, "enqueue_agent_run", AsyncMock()))

        # 这组测试没有独立沙箱进程，收到通知后在独立事务中完成空容器回收。
        async def release(run_id):
            await release_empty_sandboxes(sessions, run_id)
            return True

        self.release = release
        self.enterContext(patch.object(lease, "enqueue_sandbox_release", release))
        async with self.session() as db:
            db.add(User(uid="u", email="agent@example.test", password_hash="unused"))
            db.add(Agent(slug="general", name="通用", backend_id="LeaderAgent", internal_only=False))
            db.add(Agent(slug="search", name="检索", backend_id="SubAgentGraph", internal_only=True))
            root = AgentSession(uid="u", title="测试", thread_id="root", agent_id="general", config_snapshot={"backend_id": "LeaderAgent", "model_spec": "test:model"})
            db.add(root)
            await db.flush()
            run = await RunCreation(db).start_turn(
                root,
                agent_slug="general",
                run_id="a",
                request_id="initial",
                trigger_message_id=1,
                run_metadata={"config_snapshot": root.config_snapshot},
            )
            self.root_turn = run.turn_id
            await AgentRunRepository(db).set_running("a", worker_id="worker-a")
        self.ctx = BaseContext(uid="u", thread_id="root", run_id="a")
        self.service = self.ctx.collaboration

    @unittest.skipUnless(os.environ.get("SANDBOX_TEST_REDIS_URL"), "需要独立的 Redis 测试库")
    async def test_concurrent_runs_share_one_subscription_and_confirm_cancellation_in_db(self):
        from redis.asyncio import Redis

        from backend.infrastructure.queue.agent_runs import AGENT_RUN_CANCEL_CHANNEL
        from backend.worker.cancellation import RunCancellationListener

        self.assertEqual(config.redis_url, os.environ["SANDBOX_TEST_REDIS_URL"])
        redis = Redis.from_url(config.redis_url)
        self.addAsyncCleanup(redis.aclose)
        listener = RunCancellationListener()

        async def subscriptions():
            return (await redis.pubsub_numsub(AGENT_RUN_CANCEL_CHANNEL))[0][1]

        baseline = await subscriptions()
        duplicate, original, *other = [
            asyncio.create_task(listener.wait(rid)) for rid in ["a", "a", *(f"other-{i}" for i in range(18))]
        ]
        try:
            async with asyncio.timeout(10):
                while await subscriptions() == baseline:
                    await asyncio.sleep(0.01)
                duplicate.cancel()
                await asyncio.gather(duplicate, return_exceptions=True)
                self.assertEqual(await subscriptions(), baseline + 1)
                # 过期信号不应误取消。即便真正的通知丢失，也能从数据库恢复。
                await redis.publish(AGENT_RUN_CANCEL_CHANNEL, "other-0")
                async with self.session() as db:
                    (await db.get(AgentRun, "a")).agent_status = "cancel_requested"
                self.assertTrue(await original)
                self.assertTrue(all(not task.done() for task in other))
        finally:
            for task in (duplicate, original, *other):
                task.cancel()
            await asyncio.gather(duplicate, original, *other, return_exceptions=True)
        async with asyncio.timeout(5):
            while await subscriptions() != baseline:
                await asyncio.sleep(0.01)

    async def test_failed_cancel_subscription_never_means_user_cancelled(self):
        from backend.worker.cancellation import RunCancellationListener

        failed = asyncio.Event()

        @asynccontextmanager
        async def unavailable(channel):
            failed.set()
            raise ConnectionError("test subscription unavailable")
            yield

        with patch("backend.worker.cancellation.subscribe_redis_channel", unavailable):
            waiter = asyncio.create_task(RunCancellationListener().wait("a"))
            try:
                async with asyncio.timeout(8):
                    await failed.wait()
                    self.assertFalse(waiter.done())
                    async with self.session() as db:
                        (await db.get(AgentRun, "a")).agent_status = "cancel_requested"
                    self.assertTrue(await waiter)
            finally:
                waiter.cancel()
                await asyncio.gather(waiter, return_exceptions=True)

    async def bind_answer(self, run_id, worker_id="worker-b"):
        async with self.session() as db:
            run = await db.get(AgentRun, run_id)
            output = Message(agent_session_id=run.agent_session_id, agent_run_id=run_id, role="assistant", content="done")
            db.add(output)
            await db.flush()
            await AgentRunRepository(db).set_output_message(
                run_id=run_id, worker_id=worker_id, output_message_id=output.id,
            )

    async def spawn(self, call="first"):
        return await self.service.submit(tool_call_id=call, description="检索", agent_slug="search")

    async def test_caller_identity_tracks_depth_and_actual_inputs_across_limit_changes(self):
        async with self.session() as db:
            await save_cooperation_limits(db, max_cooperation_depth=0, max_cooperation_concurrency=2)
        with self.assertRaisesRegex(ValueError, "深度"):
            await self.spawn()
        root, _ = await self.service.cooperation_inbox(0)
        self.assertEqual((root["role"], root["depth"], root["input_ids"]), ("根会话", 0, []))
        self.assertEqual((root["run_id"], root["turn_id"]), ("a", self.root_turn))
        async with self.session() as db:
            await save_cooperation_limits(db, max_cooperation_depth=1, max_cooperation_concurrency=3)
        task = await self.spawn()
        async with self.session() as db:
            await AgentRunRepository(db).set_running(task["run_id"], worker_id="child")
        child = BaseContext(uid="u", thread_id=task["thread_id"], run_id=task["run_id"]).collaboration
        with self.assertRaisesRegex(ValueError, "深度"):
            await child.submit(tool_call_id="deep", description="检查")
        current, _ = await child.cooperation_inbox(0)
        self.assertEqual((current["role"], current["depth"], current["max_cooperation_depth"]), ("子会话", 1, 1))
        self.assertEqual(current["input_ids"], [task["input_id"]])
        self.assertEqual((current["run_id"], current["turn_id"]), (task["run_id"], task["turn_id"]))
        self.assertEqual((current["tree_occupied_slots"], current["tree_available_slots"]), (2, 1))
        async with self.session() as db:
            await save_cooperation_limits(db, max_cooperation_depth=0, max_cooperation_concurrency=1)
            original = await db.get(AgentInput, task["input_id"])
            for key, uid, thread, seq in (
                ("later", "u", task["thread_id"], 3),
                ("unrelated", "u", "root", 4),
                ("other-user", "other", task["thread_id"], 5),
                ("earlier", "u", task["thread_id"], 2),
            ):
                db.add(AgentInput(
                    request_id=key, uid=uid, thread_id=thread, queue_seq=seq, agent_id=original.agent_id,
                    content=original.content, status="dispatched", agent_request_config={},
                    dispatched_run_id=task["run_id"],
                ))
        current, _ = await child.cooperation_inbox(0)
        self.assertEqual(current["input_ids"], [task["input_id"], "earlier", "later"])
        self.assertEqual((current["tree_execution_slots"], current["tree_available_slots"]), (1, 0))
        self.assertEqual(current["max_cooperation_depth"], 0)

    async def test_concurrent_replay_branch_reuse_and_scope(self):
        first, repeated = await asyncio.gather(self.spawn(), self.spawn())
        self.assertEqual(first, repeated)
        self.enqueue.assert_awaited_once_with(first["run_id"])
        async with self.session() as db:
            await AgentRunRepository(db).set_running(first["run_id"], worker_id="worker-b")
        await self.bind_answer(first["run_id"])
        await lease.set_run_terminal(first["run_id"], worker_id="worker-b", status="completed")
        followups = await asyncio.gather(
            *(
                self.service.submit(tool_call_id=call, description="继续", thread_id=first["thread_id"])
                for call in ("1", "2")
            ),
            return_exceptions=True,
        )
        self.assertEqual(sum(x["status"] == "queued" for x in followups), 1, followups)
        self.assertEqual(len({x["input_id"] for x in followups}), 2)
        second = next(x for x in followups if x["run_id"])
        self.assertNotEqual(first["turn_id"], second["turn_id"])
        self.assertEqual(first["thread_id"], second["thread_id"])
        await self.service.cancel_turn(first["turn_id"])
        self.assertEqual((await self.service.inspect_turns([second["turn_id"]]))[0]["status"], "running")
        async with self.session() as db:
            await AgentRunRepository(db).set_running(second["run_id"], worker_id="worker-c")
        child = BaseContext(uid="u", thread_id=second["thread_id"], run_id=second["run_id"]).collaboration
        self.assertEqual((await child.inspect_turns([self.root_turn]))[0]["thread_id"], self.service.thread_id)
        grandchild = await child.submit(tool_call_id="next", agent_slug="general", description="核对")
        self.assertEqual(
            (await self.service.inspect_turns([grandchild["turn_id"]]))[0]["thread_id"], grandchild["thread_id"],
        )
        await self.service.cancel_turn(second["turn_id"])
        async with self.session() as db:
            self.assertEqual((await db.get(AgentTurn, grandchild["turn_id"])).status, "running")
            self.assertEqual((await db.get(AgentTurn, second["turn_id"])).status, "cancel_requested")
            self.assertEqual((await db.get(AgentTurn, self.root_turn)).status, "running")

    async def test_tool_checkpoint_releases_owner_and_recovers_same_turn(self):
        first, second = await self.spawn(), await self.spawn("second")
        ids = [first["turn_id"], second["turn_id"]]
        builder = StateGraph(MessagesState, context_schema=BaseContext)
        builder.add_node("tools", ToolNode(COLLABORATION_TOOLS))
        builder.add_edge(START, "tools")
        builder.add_edge("tools", END)
        graph = builder.compile(checkpointer=InMemorySaver())
        cfg = {"configurable": {"thread_id": "root", "uid": "u"}}
        message = AIMessage(
            content="", tool_calls=[{"name": "wait_for_turns", "id": "wait", "args": {"turn_ids": ids}}]
        )
        await graph.ainvoke({"messages": [message]}, cfg, context=self.ctx)
        chunks = [
            item
            async for item in check_agent_interrupt_handler(
                checkpoint=await graph.aget_state(cfg),
                runtime_metadata={},
                chunk_iterator=lambda **kwargs: kwargs,
                context=self.ctx,
            )
        ]
        self.assertEqual(chunks[0]["status"], "waiting_for_turns")
        groups = chunks[0]["groups"]
        self.assertEqual(groups[0]["tool_call_id"], "wait")
        await lease.suspend_for_turns("a", "worker-a", groups)
        self.wake.assert_not_awaited()
        async with self.session() as db:
            runs = AgentRunRepository(db)
            self.assertIsNone(await runs.agent_run_execution_repo.get_active_execution("a"))
            self.assertEqual((await runs.set_running("a", worker_id="early")).agent_status, "interrupted")
            await runs.set_running(first["run_id"], worker_id="worker-b")
        await lease.set_run_terminal(first["run_id"], status="failed", worker_id="worker-b")
        self.wake.assert_not_awaited()
        async with self.session() as db:
            self.assertTrue(
                await AgentTurnRepository(db).wait_ready({"groups": [{"turn_ids": ids, "mode": "any"}]})
            )
            await AgentRunRepository(db).set_running(second["run_id"], worker_id="worker-b")
        await self.bind_answer(second["run_id"])
        await lease.set_run_terminal(second["run_id"], status="completed", worker_id="worker-b")
        self.wake.assert_awaited_once()
        successor_id, = self.wake.await_args.args
        self.assertNotEqual(successor_id, "a")
        async with self.session() as db:
            run = await AgentRunRepository(db).set_running(successor_id, worker_id="worker-new")
            self.assertEqual((run.turn_id, run.created_by_run_id), (self.root_turn, "a"))
            execution = await AgentRunRepository(db).agent_run_execution_repo.get_active_execution(successor_id)
            self.assertEqual(execution.execution_no, 1)
        ctx = BaseContext(uid="u", thread_id="root", run_id=successor_id)
        resumed, _ = await ctx.collaboration.cooperation_inbox(0)
        self.assertEqual((resumed["run_id"], resumed["turn_id"], resumed["input_ids"]), (successor_id, self.root_turn, []))
        result = await graph.ainvoke(Command(resume=run.run_metadata["resume"]["answers"]), cfg, context=ctx)
        self.assertFalse((await graph.aget_state(cfg)).interrupts)
        self.assertEqual(
            [item["status"] for item in json.loads(result["messages"][-1].content)], ["failed", "completed"]
        )

    async def test_any_ready_before_suspension_and_redelivery_after_lost_wake(self):
        first, second = await self.spawn(), await self.spawn("other")
        async with self.session() as db:
            runs = AgentRunRepository(db)
            await runs.set_running(first["run_id"], worker_id="worker-b")
            await runs.set_running(second["run_id"], worker_id="worker-c")
        await self.bind_answer(first["run_id"])
        await lease.set_run_terminal(first["run_id"], status="completed", worker_id="worker-b")
        self.wake.assert_not_awaited()
        groups = [{"id": "early", "mode": "any", "turn_ids": [first["turn_id"], second["turn_id"]]}]
        await lease.suspend_for_turns("a", "worker-a", groups)
        self.wake.assert_awaited_once()
        initial_wake = self.wake.await_args
        successor_id, = initial_wake.args
        self.assertNotEqual(successor_id, "a")
        # 消息丢失时，巡检用同一标识补投。并发领取仍然只有一个成功。
        await lease.recover_unclaimed_pending_runs()
        self.assertEqual(self.wake.await_args_list, [initial_wake, initial_wake])
        async with self.session() as db:
            runs = AgentRunRepository(db)
            self.assertIsNotNone(await runs.set_running(successor_id, worker_id="new"))
            self.assertIsNone(await runs.set_running(successor_id, worker_id="duplicate"))
            self.assertEqual((await db.get(AgentTurn, second["turn_id"])).status, "running")

    async def test_message_delivery_is_idempotent_and_inbox_consumption_does_not_create_work(self):
        from backend.services.agent_service.middlewares.cooperation_middleware import CooperationMiddleware

        task = await self.spawn()
        async with self.session() as db:
            db.add(AgentSession(uid="u", title="独立", thread_id="peer", agent_id="general", config_snapshot={"backend_id": "LeaderAgent", "model_spec": "test:model"}))
            db.add(AgentSession(uid="other", title="他人", thread_id="other", agent_id="general", config_snapshot={"backend_id": "LeaderAgent", "model_spec": "test:model"}))
            await AgentRunRepository(db).set_running(task["run_id"], worker_id="child")
        child = BaseContext(uid="u", thread_id=task["thread_id"], run_id=task["run_id"], request_id=task["input_id"])
        delivery = {"target": task["thread_id"], "content": "补充资料", "tool_call_id": "memo"}
        first, repeated = await asyncio.gather(self.service.send_message(**delivery), self.service.send_message(**delivery))
        self.assertEqual(first, repeated)
        with self.assertRaises(ValueError):
            await self.service.send_message(**{**delivery, "content": "不同意图"})
        with self.assertRaises(ValueError):
            await self.service.send_message(**{**delivery, "target": "peer"})
        with self.assertRaises((ValueError, LookupError)):
            await self.service.send_message(target="other", content="不可见", tool_call_id="private")
        with self.assertRaises((ValueError, LookupError)):
            await self.service.wait_sessions(["other"])
        with self.assertRaises(ValueError):
            await self.service.wait_sessions(["root"])
        await self.service.send_message(target="peer", content="独立会话信息", tool_call_id="peer")
        from langchain.agents import create_agent
        from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
        from langchain_core.messages import HumanMessage

        prompts = []

        class CaptureModel(FakeMessagesListChatModel):
            def _generate(self, messages, *args, **kwargs):
                prompts.append(messages[0].text)
                return super()._generate(messages, *args, **kwargs)

        graph = create_agent(
            model=CaptureModel(responses=[AIMessage(content="收到")]),
            middleware=[CooperationMiddleware()], context_schema=BaseContext,
            checkpointer=InMemorySaver(),
        )
        cfg = {"configurable": {"thread_id": task["thread_id"]}}
        for question, limit in (("查看补充信息", 4), ("继续", 1)):
            async with self.session() as db:
                await save_cooperation_limits(db, max_cooperation_depth=2, max_cooperation_concurrency=limit)
            await graph.ainvoke({"messages": [HumanMessage(content=question)]}, cfg, context=child)
            state = (await graph.aget_state(cfg)).values
            self.assertEqual(state["cooperation_identity"]["tree_execution_slots"], limit)
            self.assertEqual(json.loads(prompts[-1].splitlines()[-1]), state["cooperation_identity"])
            self.assertEqual(state["cooperation_identity"]["input_ids"], [task["input_id"]])
            self.assertEqual(state["cooperation_identity"]["tree_occupied_slots"], 2)
            self.assertEqual(state["cooperation_cursor"], first["message_id"])
            self.assertEqual(sum(m.id == f"cooperation:{first['message_id']}" for m in state["messages"]), 1)
        result = await child.collaboration.wait_sessions(["root"])
        self.assertEqual([e["content"] for e in result["updates"]], ["补充资料"])
        waiting = await child.collaboration.wait_sessions(["root"], after_cursor=result["cursor"])
        self.assertEqual(waiting["name"], "wait_sessions")
        async with self.session() as db:
            self.assertEqual(len((await db.scalars(select(CooperationEvent))).all()), 2)
            self.assertEqual(len((await db.scalars(select(AgentTurn))).all()), 2)
            self.assertEqual(len((await db.scalars(select(AgentInput))).all()), 1)

    async def test_event_wait_timeout_preserves_target_and_replay_keeps_original_message(self):
        from datetime import UTC, datetime, timedelta

        from backend.services.agent_service.collaboration.recovery import recover_wait

        child = await self.spawn()
        delivery = {"target": child["thread_id"], "content": "前一执行段的信息", "tool_call_id": "memo"}
        original = await self.service.send_message(**delivery)
        group = await self.service.wait_sessions([child["thread_id"]], timeout_seconds=60)
        self.assertEqual(group["name"], "wait_sessions")
        group["id"] = "wait"
        await lease.suspend_for_turns("a", "worker-a", [group])
        self.wake.assert_not_awaited()
        async with self.session() as db:
            successor = await recover_wait(db, self.root_turn, now=datetime.now(UTC) + timedelta(minutes=2))
            self.assertEqual(successor.run_metadata["resume"]["answers"], {"wait": False})
            await AgentRunRepository(db).set_running(successor.id, worker_id="next")
            self.assertEqual((await db.get(AgentTurn, child["turn_id"])).status, "running")
        resumed = BaseContext(uid="u", thread_id="root", run_id=successor.id)
        self.assertEqual(await resumed.collaboration.send_message(**delivery), original)

    async def test_event_wait_recovers_on_message_and_later_observes_the_exact_turn_status(self):
        task = await self.spawn()
        graph_builder = StateGraph(MessagesState, context_schema=BaseContext)
        graph_builder.add_node("tools", ToolNode(COLLABORATION_TOOLS))
        graph_builder.add_edge(START, "tools")
        graph_builder.add_edge("tools", END)
        graph = graph_builder.compile(checkpointer=InMemorySaver())
        cfg = {"configurable": {"thread_id": "root", "uid": "u"}}
        message = AIMessage(
            content="", tool_calls=[{"name": "wait_sessions", "id": "w", "args": {"targets": [task["thread_id"]]}}],
        )
        await graph.ainvoke({"messages": [message]}, cfg, context=self.ctx)
        chunks = [item async for item in check_agent_interrupt_handler(
            checkpoint=await graph.aget_state(cfg), runtime_metadata={},
            chunk_iterator=lambda **kwargs: kwargs, context=self.ctx,
        )]
        groups = chunks[0]["groups"]
        self.assertEqual(groups[0]["thread_ids"], [task["thread_id"]])
        self.assertEqual(groups[0]["after_cursor"], 0)
        await lease.suspend_for_turns("a", "worker-a", groups)
        self.wake.assert_not_awaited()
        async with self.session() as db:
            await AgentRunRepository(db).set_running(task["run_id"], worker_id="child")
        child = BaseContext(uid="u", thread_id=task["thread_id"], run_id=task["run_id"])
        sent = await child.collaboration.send_message(target="root", content="阶段结果", tool_call_id="progress")
        await asyncio.gather(lease.recover_cooperation_waits(), lease.recover_cooperation_waits())
        self.wake.assert_awaited_once()
        successor_id, = self.wake.await_args.args
        async with self.session() as db:
            successor = await AgentRunRepository(db).set_running(successor_id, worker_id="next")
        resumed = BaseContext(uid="u", thread_id="root", run_id=successor_id)
        result = await graph.ainvoke(Command(resume=successor.run_metadata["resume"]["answers"]), cfg, context=resumed)
        self.assertFalse((await graph.aget_state(cfg)).interrupts)
        delivered = json.loads(result["messages"][-1].content)
        self.assertEqual(delivered["cursor"], sent["message_id"])
        self.assertEqual(delivered["updates"][0]["content"], "阶段结果")
        async with self.session() as db:
            await AgentRunRepository(db).set_agent_terminal(task["run_id"], status="failed", worker_id="child")
        info = await resumed.collaboration.wait_sessions([task["thread_id"]], after_cursor=delivered["cursor"])
        self.assertEqual(len(info["updates"]), 1)
        self.assertEqual(info["updates"][0]["status"], "failed")
        self.assertEqual(info["updates"][0]["turn_id"], task["turn_id"])

    async def test_input_wait_recovers_exactly_once_when_three_workers_receive_the_same_notification(self):
        task = await self.spawn()
        other = await self.service.submit(name="review", tool_call_id="review", description="复核", mode="root")
        inputs = [task["input_id"], other["input_id"]]
        graph_builder = StateGraph(MessagesState, context_schema=BaseContext)
        graph_builder.add_node("tools", ToolNode(COLLABORATION_TOOLS))
        graph_builder.add_edge(START, "tools")
        graph_builder.add_edge("tools", END)
        graph = graph_builder.compile(checkpointer=InMemorySaver())
        cfg = {"configurable": {"thread_id": "root", "uid": "u"}}
        message = AIMessage(
            content="", tool_calls=[{"name": "wait_inputs", "id": "w1", "args": {"input_ids": inputs}}],
        )
        await graph.ainvoke({"messages": [message]}, cfg, context=self.ctx)
        chunks = [item async for item in check_agent_interrupt_handler(
            checkpoint=await graph.aget_state(cfg), runtime_metadata={},
            chunk_iterator=lambda **kwargs: kwargs, context=self.ctx,
        )]
        groups = chunks[0]["groups"]
        self.assertEqual(groups[0]["input_ids"], inputs)
        await lease.suspend_for_turns("a", "worker-a", groups)
        self.wake.assert_not_awaited()
        async with self.session() as db:
            runs = AgentRunRepository(db)
            await runs.set_running(task["run_id"], worker_id="child")
            await runs.set_agent_terminal(task["run_id"], status="failed", worker_id="child")
        await lease.recover_cooperation_waits(completed_turn_id=task["turn_id"])
        self.wake.assert_not_awaited()
        async with self.session() as db:
            await AgentRunRepository(db).set_running(other["run_id"], worker_id="review")
        await self.bind_answer(other["run_id"], worker_id="review")
        async with self.session() as db:
            await AgentRunRepository(db).set_agent_terminal(other["run_id"], status="completed", worker_id="review")
            self.assertEqual(await AgentTurnRepository(db).cooperation_waiters(other["turn_id"]), [self.root_turn])
        await asyncio.gather(
            lease.recover_cooperation_waits(),
            lease.recover_cooperation_waits(completed_turn_id=other["turn_id"]),
            lease.recover_cooperation_waits(waiting_turn_id=self.root_turn),
        )
        self.wake.assert_awaited_once()
        successor_id, = self.wake.await_args.args
        async with self.session() as db:
            successor = await AgentRunRepository(db).set_running(successor_id, worker_id="next")
            segment_ids = (await db.scalars(select(AgentRun.id).where(AgentRun.turn_id == self.root_turn))).all()
            self.assertCountEqual(segment_ids, ["a", successor_id])
        resumed = BaseContext(uid="u", thread_id="root", run_id=successor_id)
        result = await graph.ainvoke(Command(resume=successor.run_metadata["resume"]["answers"]), cfg, context=resumed)
        self.assertFalse((await graph.aget_state(cfg)).interrupts)
        info = json.loads(result["messages"][-1].content)
        self.assertFalse(info["wait_timed_out"])
        self.assertEqual([item["input_id"] for item in info["results"]], inputs)
        self.assertEqual([item["status"] for item in info["results"]], ["failed", "completed"])
        self.assertEqual(info["results"][1]["result"], "done")

    async def test_cancel_suspended_run_closes_its_turn_and_prevents_late_wake(self):
        task = await self.spawn()
        await lease.suspend_for_turns(
            "a", "worker-a", [{"id": "wait", "mode": "all", "turn_ids": [task["turn_id"]]}]
        )
        async with self.session() as db:
            await run_service.request_cancel_agent_run(run_id="a", current_uid="u", db=db)
        from backend.services.agent_service.execution import cancellation_cleanup

        async with self.session() as db:
            self.assertEqual((await db.get(AgentTurn, self.root_turn)).status, "cancel_requested")
        await lease.wake_turn_waiters(task["turn_id"])
        await lease.recover_unclaimed_pending_runs()
        with patch.object(cancellation_cleanup, "_cleanup_graph", AsyncMock()) as cleanup:
            self.assertEqual(await cancellation_cleanup.reconcile_checkpoints(), 1)
            cleanup.assert_awaited_once()
        self.wake.assert_awaited_once_with(task["run_id"])
        async with self.session() as db:
            self.assertEqual((await db.get(AgentTurn, self.root_turn)).status, "cancelled")
            self.assertEqual((await db.get(AgentTurn, task["turn_id"])).status, "running")
            self.assertIsNone(await AgentRunRepository(db).agent_run_execution_repo.get_active_execution("a"))

    async def test_interruption_keeps_turn_and_resume_delivers_final_message(self):
        task = await self.spawn()
        payload = {
            "name": "ask_user",
            "questions": [
                {"question_id": "q", "question": "继续？", "options": [{"label": "继续", "value": "yes"}]}
            ],
        }
        async with self.session() as db:
            runs = AgentRunRepository(db)
            await runs.set_running(task["run_id"], worker_id="worker-b")
            await runs.set_agent_terminal(
                task["run_id"], status="interrupted", worker_id="worker-b", error=json.dumps(payload)
            )
        # 直接写入中断状态时不会触发 Worker 的提交后通知。
        await self.release(task["run_id"])
        waiting = (await self.service.inspect_turns([task["turn_id"]]))[0]
        self.assertFalse(waiting["terminal"])
        self.assertEqual(waiting["status"], "waiting")
        async with self.session() as db:
            resume = await run_service.create_resume_agent_run(
                db=db,
                current_user=SimpleNamespace(uid="u"),
                interrupted_run_id=task["run_id"],
                agent_id="search",
                thread_id=task["thread_id"],
                request_metadata={"type": "resume", "resume": {"answers": {"q": "yes"}}},
            )
            self.assertEqual(resume.turn_id, task["turn_id"])
            runs = AgentRunRepository(db)
            await runs.set_running(resume.id, worker_id="next")
            output = Message(
                agent_session_id=resume.agent_session_id,
                agent_run_id=resume.id,
                role="assistant",
                content="verified",
            )
            db.add(output)
            await db.flush()
            await runs.set_output_message(run_id=resume.id, output_message_id=output.id, worker_id="next")
            await runs.set_agent_terminal(resume.id, status="completed", worker_id="next")
            self.assertEqual(len((await db.scalars(select(AgentTurn))).all()), 2)
        task_result = (await self.service.inspect_turns([task["turn_id"]]))[0]
        self.assertEqual(task_result["run_id"], resume.id)
        self.assertEqual(task_result["result"], "verified")

    @unittest.skipUnless(os.environ.get("SANDBOX_TEST_REDIS_URL"), "需要独立的 Redis 测试库")
    async def test_one_arq_slot_runs_delegated_task_before_resuming_caller(self):
        """固定模型输出，使用真实 Worker、队列、租约、会话和等待逻辑。"""
        from backend.infrastructure.queue import agent_runs as queue
        from backend.infrastructure.storage import close_async_redis_client, create_arq_pool
        from backend.services.agent_service.event_types import AgentSessionEventType as EventType
        from backend.worker.app import ArqWorker
        from backend.worker.jobs import agent_run as job

        self.assertEqual(config.redis_url, os.environ["SANDBOX_TEST_REDIS_URL"])
        pool = await create_arq_pool()
        self.addAsyncCleanup(close_async_redis_client)
        queue_name = "test-collaboration-" + uuid4().hex
        self.enterContext(patch.object(config, "arq_queue_name", queue_name))
        self.enterContext(patch.object(queue, "_arq_pool", pool))
        self.enterContext(patch.object(scheduler, "enqueue_agent_run", queue.enqueue_agent_run))
        self.enterContext(patch.object(lease, "enqueue_agent_run", queue.enqueue_agent_run))
        worker = ArqWorker(
            functions=[job.process_agent_run],
            redis_pool=pool,
            queue_name=queue_name,
            handle_signals=False,
            burst=True,
            max_jobs=1,
            keep_result=60,
            poll_delay=0.05,
        )
        self.addAsyncCleanup(worker.close)
        async with self.session() as db:
            root = AgentSession(uid="u", title="独立测试", thread_id="arq", agent_id="general", config_snapshot={"backend_id": "LeaderAgent", "model_spec": "test:model"})
            db.add(root)
            await db.flush()
            message = Message(agent_session_id=root.id, role="human", content="查资料", message_type="text")
            db.add(message)
            await db.flush()
            run = await RunCreation(db).start_turn(
                root,
                agent_slug=root.agent_id,
                request_id="start",
                trigger_message_id=message.id,
                run_metadata={"config_snapshot": root.config_snapshot},
            )
            message.agent_run_id = run.id

        ctx = BaseContext(uid="u", thread_id="arq", run_id=run.id)
        steps = []
        task = {}

        async def stream(*, agent_slug, runtime_metadata, thread_id, **kwargs):
            steps.append((agent_slug, runtime_metadata["run_id"]))
            if agent_slug == "general":
                task.update(
                    await ctx.collaboration.submit(tool_call_id="arq", agent_slug="search", description="查资料")
                )
                yield {
                    "type": EventType.WAITING,
                    "thread_id": thread_id,
                    "status": "waiting_for_turns",
                    "groups": [{"id": "i", "mode": "all", "turn_ids": [task["turn_id"]]}],
                }
            else:
                await self.bind_answer(runtime_metadata["run_id"], runtime_metadata["worker_id"])
                yield {"type": EventType.COMPLETED, "thread_id": thread_id, "status": "finished"}

        async def resume(*, resume_input, runtime_metadata, thread_id, **kwargs):
            self.assertEqual(resume_input, {"i": True})
            resumed = BaseContext(uid="u", thread_id="arq", run_id=runtime_metadata["run_id"])
            (result,) = await resumed.collaboration.inspect_turns([task["turn_id"]])
            self.assertEqual(result["status"], "completed")
            steps.append(("resume", runtime_metadata["run_id"]))
            await self.bind_answer(runtime_metadata["run_id"], runtime_metadata["worker_id"])
            yield {"type": EventType.COMPLETED, "thread_id": thread_id, "status": "finished"}

        with patch.object(job, "stream_agent_response", stream), patch.object(job, "resume_agent_response", resume):
            await queue.enqueue_agent_run(run.id)
            await asyncio.wait_for(worker.async_run(), timeout=60)
        self.assertEqual(worker.jobs_failed, 0)
        async with self.session() as db:
            turn = await db.get(AgentTurn, run.turn_id)
            self.assertEqual(turn.status, "completed")
            self.assertNotEqual(turn.current_run_id, run.id)
            self.assertEqual(steps, [("general", run.id), ("search", task["run_id"]), ("resume", turn.current_run_id)])
            rows = await db.execute(
                select(AgentRunExecution.run_id, AgentRunExecution.status)
                .where(AgentRunExecution.run_id.in_([run.id, turn.current_run_id]))
            )
            self.assertCountEqual(rows.all(), [(run.id, "interrupted"), (turn.current_run_id, "completed")])
