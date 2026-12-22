"""真实 SQL 会话分化和模型绑定，替换外部模型目录与 ARQ 投递。"""

import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.agents.repositories import AgentRunRepository
from backend.agents.services import collaboration_service, request_queue_service
from backend.agents.services.collaboration_service import CollaborationService
from backend.database.models import Agent, AgentRun, AgentRunExecution, AgentSession, AgentSessionRelation, AgentTurn, Message, Project, ToolCall
from test.support.schema import create_test_tables
from test.support.sqlite import AsyncSessionAdapter as _sqlite_async_adapter


class CollaborationModelTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            create_test_tables(conn, Agent, Project, AgentSession, AgentSessionRelation, AgentTurn, Message, AgentRun, AgentRunExecution, ToolCall)
        self.db = Session(engine, expire_on_commit=False)
        self.addCleanup(self.db.close)
        self.agent = Agent(slug="search", backend_id="SubAgentGraph", name="检索", agent_config={"model_spec": "deepseek:deepseek-v4-flash"})
        self.db.add_all([self.agent, AgentSession(id=1, title="测试", thread_id="caller", uid="u", agent_id="general")])
        self.db.flush()
        self.db.add(AgentTurn(id="turn-a", agent_session_id=1))
        self.db.flush()
        self.parent = AgentRun(id="run-a", thread_id="caller", agent_session_id=1, turn_id="turn-a", uid="u", agent_id="general", run_metadata={"model_spec": "dashscope:qwen3.8-max"}, agent_status="running")
        self.db.add(self.parent)
        self.db.commit()
        self.session = _sqlite_async_adapter(self.db)
        self.service = CollaborationService("u", "caller", "run-a")

        @asynccontextmanager
        async def session():
            try:
                yield self.session
                self.db.commit()
            except Exception:
                self.db.rollback()
                raise

        async def resolve_model(_db, model_ref, *, category):
            if not model_ref:
                raise ValueError("未指定模型")
            return SimpleNamespace(model_ref=model_ref, category=category)

        self.resolve_model = self.enterContext(patch.object(collaboration_service, "get_enabled_model", AsyncMock(side_effect=resolve_model)))
        self.enterContext(patch.object(collaboration_service, "session_context", session))
        self.enqueue = self.enterContext(patch.object(request_queue_service, "enqueue_agent_run", AsyncMock()))

    async def create(self):
        return await self.service.submit(tool_call_id="tool-1", agent_slug="search", description="调查资料")

    async def test_child_binds_its_own_agent_model_and_run_snapshot(self):
        record = await self.create()
        self.assertEqual(await self.create(), record)
        run = self.db.get(AgentRun, record["run_id"])
        session = self.db.get(AgentSession, run.agent_session_id)
        self.assertEqual(session.agent_session_metadata, {"model_spec": "deepseek:deepseek-v4-flash"})
        self.assertEqual(run.run_metadata, {"model_spec": "deepseek:deepseek-v4-flash", "tool_call_id": "tool-1"})
        self.assertEqual(run.turn_id, record["turn_id"])
        self.assertNotEqual(record["thread_id"], "caller")
        relation = self.db.query(AgentSessionRelation).one()
        self.assertEqual((relation.uid, relation.created_by_run_id, relation.child_agent_session_id), ("u", "run-a", session.id))
        self.assertEqual(self.db.get(Message, run.trigger_message_id).agent_run_id, run.id)
        self.enqueue.assert_awaited_once_with(record["run_id"])

    async def test_replayed_tool_call_cannot_change_the_task(self):
        await self.create()
        with self.assertRaisesRegex(ValueError, "工具调用标识冲突"):
            await self.service.submit(tool_call_id="tool-1", agent_slug="search", description="另一项任务")
        self.enqueue.assert_awaited_once()

    async def test_missing_agent_model_inherits_parent_run_model(self):
        self.agent.agent_config = {}
        record = await self.create()
        self.assertEqual(self.db.get(AgentRun, record["run_id"]).run_metadata["model_spec"], "dashscope:qwen3.8-max")

    async def test_missing_both_agent_and_parent_model_fails(self):
        self.agent.agent_config = {}
        self.parent.run_metadata = {}
        with self.assertRaisesRegex(ValueError, "未指定模型"):
            await self.create()
        self.assertEqual(self.db.query(AgentSession).count(), 1)
        self.assertEqual(self.db.query(AgentRun).count(), 1)

    async def test_unavailable_model_stops_before_creating_child(self):
        self.resolve_model.side_effect = ValueError("模型未配置")
        with self.assertRaisesRegex(ValueError, "模型未配置"):
            await self.create()
        self.assertEqual(self.db.query(AgentSession).count(), 1)
        self.assertEqual(self.db.query(AgentRun).count(), 1)
        self.enqueue.assert_not_awaited()

    async def test_new_turn_on_same_branch_and_unrelated_caller_denied(self):
        first = await self.create()
        kwargs = dict(thread_id=first["thread_id"], tool_call_id="tool-2", description="继续")
        with self.assertRaisesRegex(ValueError, "未结束"):
            await self.service.submit(**kwargs)
        runs = AgentRunRepository(self.session)
        run = await runs.set_running(first["run_id"], worker_id="owner")
        output = Message(agent_session_id=run.agent_session_id, agent_run_id=run.id, role="assistant", content="done")
        self.db.add(output)
        self.db.flush()
        await runs.set_output_message(run_id=run.id, worker_id="owner", output_message_id=output.id)
        await runs.set_agent_terminal(first["run_id"], status="completed", worker_id="owner")
        second = await self.service.submit(**kwargs)
        self.assertEqual(first["thread_id"], second["thread_id"])
        self.assertNotEqual(first["turn_id"], second["turn_id"])
        items = await self.service.inspect_turns([first["turn_id"], second["turn_id"]])
        self.assertEqual([item["status"] for item in items], ["completed", "running"])
        with self.assertRaises(ValueError):
            await CollaborationService("stranger", "caller", "run-a").cancel_turn(first["turn_id"])
        with self.assertRaises(ValueError):
            await self.service.submit(thread_id="caller", tool_call_id="recurse", description="越权")
        self.assertEqual(self.db.query(AgentSessionRelation).count(), 1)

    async def test_enqueue_failure_closes_both_run_and_turn(self):
        self.enqueue.side_effect = ConnectionError("queue unavailable")
        receipt = await self.create()
        self.assertEqual(receipt["status"], "failed")
        self.assertEqual(self.db.get(AgentTurn, receipt["turn_id"]).status, "failed")
