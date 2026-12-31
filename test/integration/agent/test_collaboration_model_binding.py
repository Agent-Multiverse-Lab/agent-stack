"""真实 SQL 会话分化和模型绑定，替换外部模型目录与 ARQ 投递。"""

import unittest
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.infrastructure.database.models import Agent, AgentInput, AgentRun, AgentRunExecution, AgentSession, AgentSessionRelation, AgentTurn, Message, Project, ToolCall
from backend.services.agent_service.collaboration import dispatch as collaboration_service
from backend.services.agent_service.collaboration.dispatch import CollaborationService
from backend.services.agent_service.collaboration.recovery import recover_wait
from backend.services.agent_service.execution import scheduler
from backend.services.agent_service.execution.checkpoint_messages import save_message_from_langgraph_state
from backend.services.agent_service.models.docker_sandbox import DockerSandbox
from backend.services.agent_service.repositories import AgentRunRepository, AgentTurnRepository
from backend.services.agent_service.sessions.management import update_thread
from test.support.sandbox_cleanup import release_sandbox
from test.support.schema import create_test_tables
from test.support.sqlite import AsyncSessionAdapter as _sqlite_async_adapter


class CollaborationModelTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            create_test_tables(conn, Agent, Project, AgentSession, AgentSessionRelation, AgentTurn, Message, AgentRun, AgentRunExecution, AgentInput, ToolCall, DockerSandbox)
        self.db = Session(engine, expire_on_commit=False)
        self.addCleanup(self.db.close)
        self.agent = Agent(slug="search", backend_id="SubAgentGraph", name="检索", agent_config={"model_spec": "deepseek:deepseek-v4-flash"})
        self.db.add_all([self.agent, AgentSession(id=1, title="测试", thread_id="caller", uid="u", agent_id="general")])
        self.db.flush()
        self.db.add(AgentTurn(id="turn-a", agent_session_id=1))
        self.db.flush()
        self.parent = AgentRun(
            id="run-a", thread_id="caller", agent_session_id=1, turn_id="turn-a", uid="u", agent_id="general", agent_status="running",
            run_metadata={"config_snapshot": {"backend_id": "LeaderAgent", "model_spec": "dashscope:qwen3.8-max", "system_prompt": "parent"}},
        )
        self.db.add(self.parent)
        self.db.flush()
        self.db.get(AgentTurn, "turn-a").current_run_id = self.parent.id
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
        self.enqueue = self.enterContext(patch.object(scheduler, "enqueue_agent_run", AsyncMock()))

    async def create(self):
        return await self.service.submit(tool_call_id="tool-1", agent_slug="search", description="调查资料")

    async def test_child_binds_its_own_agent_model_and_run_snapshot(self):
        record = await self.create()
        self.assertEqual(await self.create(), record)
        run = self.db.get(AgentRun, record["run_id"])
        session = self.db.get(AgentSession, run.agent_session_id)
        self.assertEqual(session.agent_session_metadata, {})
        self.assertEqual(session.config_snapshot["backend_id"], "SubAgentGraph")
        self.assertEqual(run.run_metadata, {
            "config_snapshot": session.config_snapshot,
            "tool_call_id": "tool-1", "request_id": record["input_id"],
        })
        self.assertEqual(session.config_snapshot["model_spec"], "deepseek:deepseek-v4-flash")
        self.assertFalse(session.config_snapshot["require_mcp_tools"])
        self.assertEqual(run.turn_id, record["turn_id"])
        self.assertNotEqual(record["thread_id"], "caller")
        relation = self.db.query(AgentSessionRelation).one()
        self.assertEqual((relation.uid, relation.created_by_run_id, relation.child_agent_session_id), ("u", "run-a", session.id))
        self.assertEqual(self.db.get(Message, run.trigger_message_id).agent_run_id, run.id)
        self.enqueue.assert_awaited_once_with(record["run_id"])

    async def test_child_uses_callers_run_snapshot_unless_another_role_is_selected(self):
        self.db.add(Agent(slug="general", backend_id="LeaderAgent", name="通用", internal_only=False))
        self.db.get(AgentSession, 1).config_snapshot = {"backend_id": "LeaderAgent", "system_prompt": "later"}
        self.agent.agent_config = {**self.agent.agent_config, "system_prompt": "search"}
        self.db.commit()
        child = await self.service.submit(description="继承", tool_call_id="same")
        search = await self.create()
        for record, prompt in ((child, "parent"), (search, "search")):
            item = self.db.get(AgentInput, record["input_id"])
            run = self.db.get(AgentRun, record["run_id"])
            self.assertEqual(item.agent_request_config["config_snapshot"]["system_prompt"], prompt)
            self.assertEqual(run.run_metadata["config_snapshot"], item.agent_request_config["config_snapshot"])

    async def test_only_scoped_children_inherit_this_turns_tool_trust(self):
        self.db.add(Agent(slug="general", backend_id="LeaderAgent", name="通用", internal_only=False))
        self.parent.run_metadata = {"config_snapshot": {**self.parent.run_metadata["config_snapshot"], "tool_approval_mode": "always_trust"}}
        self.db.commit()
        child = await self.create()
        root = await self.service.submit(mode="root", tool_call_id="root", description="独立")
        self.assertEqual(self.db.get(AgentRun, child["run_id"]).run_metadata["config_snapshot"]["tool_approval_mode"], "always_trust")
        self.assertEqual(self.db.get(AgentRun, root["run_id"]).run_metadata["config_snapshot"]["tool_approval_mode"], "default")

    async def test_replayed_tool_call_cannot_change_the_task(self):
        await self.create()
        with self.assertRaisesRegex(ValueError, "工具调用标识冲突"):
            await self.service.submit(tool_call_id="tool-1", agent_slug="search", description="另一项任务")
        self.enqueue.assert_awaited_once()

    async def test_missing_agent_model_inherits_parent_run_model(self):
        self.agent.agent_config = {}
        record = await self.create()
        self.assertEqual(self.db.get(AgentRun, record["run_id"]).run_metadata["config_snapshot"]["model_spec"], "dashscope:qwen3.8-max")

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
        queued = await self.service.submit(**kwargs)
        self.assertEqual((queued["status"], queued["turn_id"]), ("queued", None))
        self.assertEqual(await self.service.submit(**kwargs), queued)
        runs = AgentRunRepository(self.session)
        run = await runs.set_running(first["run_id"], worker_id="owner")
        output = Message(agent_session_id=run.agent_session_id, agent_run_id=run.id, role="assistant", content="done")
        self.db.add(output)
        self.db.flush()
        await runs.set_output_message(run_id=run.id, worker_id="owner", output_message_id=output.id)
        await runs.set_agent_terminal(first["run_id"], status="completed", worker_id="owner")
        with patch.object(scheduler, "session_context", collaboration_service.session_context), patch.object(
            scheduler, "get_enabled_model", self.resolve_model,
        ):
            self.assertIsNone(await scheduler.dispatch_next_queued_request(first["thread_id"]))
            await release_sandbox(self.db, first["run_id"])
            self.assertIsNotNone(await scheduler.dispatch_next_queued_request(first["thread_id"]))
        second, = await self.service.inspect_inputs([queued["input_id"]])
        self.assertEqual(first["thread_id"], second["thread_id"])
        self.assertNotEqual(first["turn_id"], second["turn_id"])
        items = await self.service.inspect_turns([first["turn_id"], second["turn_id"]])
        self.assertEqual([item["status"] for item in items], ["completed", "running"])
        with self.assertRaises(ValueError):
            await CollaborationService("stranger", "caller", "run-a").cancel_turn(first["turn_id"])
        with self.assertRaises(ValueError):
            await self.service.submit(thread_id="caller", tool_call_id="recurse", description="越权")
        self.assertEqual(self.db.query(AgentSessionRelation).count(), 1)

    async def test_directory_filters_owner_and_project_and_excludes_orphaned_members(self):
        self.db.add(Project(uid="u", name="外部项目", project_id="elsewhere"))
        self.db.flush()
        for index in range(12):
            self.db.add(AgentSession(
                uid="u", agent_id="search", thread_id=f"next-{index}", title=f"other-{index}",
                project_id="elsewhere", tree_root_thread_id=f"next-{index}",
            ))
        self.db.add_all([
            AgentSession(uid="stranger", agent_id="search", thread_id="private", title="private"),
            AgentSession(uid="u", agent_id="search", thread_id="removed", title="gone", deleted_at=datetime.now(UTC)),
            AgentSession(uid="u", agent_id="search", thread_id="orphan", title="gone", tree_root_thread_id="caller"),
        ])
        self.db.commit()
        self.assertEqual([row["thread_id"] for row in await self.service.list_sessions()], ["caller"])
        page1 = await self.service.list_sessions("all")
        page2 = await self.service.list_sessions("all", offset=10)
        self.assertEqual((len(page1), len(page2)), (10, 3))
        self.assertEqual({row["thread_id"] for row in page1 + page2}, {"caller", *(f"next-{i}" for i in range(12))})
        for invalid in ("private", "removed", "orphan", "/root/missing"):
            with self.assertRaises(ValueError):
                await self.service.submit(target=invalid, description="任务", tool_call_id=invalid)
        for scope, offset in (("all", -1), ("unknown", 0)):
            with self.assertRaises(ValueError):
                await self.service.list_sessions(scope, offset)
        self.assertEqual(self.db.query(AgentInput).count(), 0)

    async def test_sibling_and_cross_root_dispatch_are_scoped_replayable_and_independent(self):
        self.db.add(Agent(slug="general", backend_id="LeaderAgent", name="通用", internal_only=False))
        self.db.commit()
        writer = await self.service.submit(name="writer", tool_call_id="w", description="写作")
        other = await self.service.submit(name="other", mode="root", tool_call_id="o", description="独立")
        editor = await self.service.submit(name="editor", tool_call_id="e", description="编辑")
        await AgentRunRepository(self.session).set_running(editor["run_id"], worker_id="editor")
        sender = CollaborationService("u", editor["thread_id"], editor["run_id"])
        work = dict(tool_call_id="edit", description="修订")
        receipt = await sender.submit(target="/root/writer", **work)
        self.assertEqual(receipt["thread_id"], writer["thread_id"])
        self.assertEqual(receipt, await sender.submit(target=writer["thread_id"], **work))
        self.assertEqual(receipt["status"], "queued")
        queued = await sender.submit(target=other["thread_id"], description="其他工作", tool_call_id="new")
        self.assertEqual(queued["thread_id"], other["thread_id"])
        self.assertEqual((await sender.inspect_inputs([writer["input_id"]]))[0]["turn_id"], writer["turn_id"])
        unrelated = await AgentRunRepository(self.session).set_running(other["run_id"], worker_id="other")
        with self.assertRaises(ValueError):
            await CollaborationService("u", other["thread_id"], unrelated.id).submit(target="/root/writer", **work)
        with self.assertRaisesRegex(ValueError, "标识冲突"):
            await sender.submit(target=other["thread_id"], **work)
        self.db.query(AgentSessionRelation).filter_by(child_agent_session_id=(
            self.db.query(AgentSession).filter_by(thread_id=writer["thread_id"]).one().id
        )).one().deleted_at = datetime.now(UTC)
        self.db.commit()
        for fetch in (sender.inspect_inputs([writer["input_id"]]), sender.inspect_turns([writer["turn_id"]])):
            with self.assertRaises(ValueError):
                await fetch

    async def test_detached_member_cannot_use_a_still_running_lease_to_contact_other_sessions(self):
        member = await self.create()
        await AgentRunRepository(self.session).set_running(member["run_id"], worker_id="detached")
        sender = CollaborationService("u", member["thread_id"], member["run_id"])
        self.db.query(AgentSessionRelation).one().deleted_at = datetime.now(UTC)
        self.db.commit()
        with self.assertRaisesRegex(ValueError, "已脱离协作树"):
            await sender.list_sessions(scope="all")
        with self.assertRaisesRegex(ValueError, "已脱离协作树"):
            await sender.submit(target="caller", description="已撤回", tool_call_id="detached")

    async def test_named_children_and_replay_keep_project_and_configuration(self):
        parent = self.db.get(AgentSession, 1)
        self.db.add(Project(uid="u", name="", project_id="project-1", selection_status="implicit", managed=True))
        self.db.flush()
        parent.project_id = "project-1"
        parent.workdir_path = "projects/20261226/test01"
        parent.config_snapshot = {"backend_id": "LeaderAgent", "system_prompt": "parent"}
        self.db.add(Agent(slug="general", backend_id="LeaderAgent", name="通用", internal_only=False, agent_config={"system_prompt": "new"}))
        self.db.commit()
        args = dict(name="research", description="资料", tool_call_id="split")
        task = await self.service.submit(**args)
        self.assertEqual(task["project_id"], "project-1")
        self.assertEqual(self.db.query(AgentSession).filter_by(thread_id=task["thread_id"]).one().workdir_path, parent.workdir_path)
        self.assertEqual(task["path"], "/root/research")
        self.assertEqual(task["root_thread_id"], "caller")
        self.assertEqual(self.db.query(AgentSession).filter_by(thread_id=task["thread_id"]).one().config_snapshot["system_prompt"], "parent")
        self.assertEqual([i["path"] for i in await self.service.list_sessions()], ["/root", "/root/research"])
        followup = dict(tool_call_id="more", description="补充")
        queued = await self.service.submit(target="research", **followup)
        self.assertEqual((queued["thread_id"], queued["status"]), (task["thread_id"], "queued"))
        self.assertEqual(queued, await self.service.submit(target="/root/research", **followup))
        with self.assertRaisesRegex(ValueError, "直属子会话"):
            await self.service.submit(target="/root", **followup)
        with self.assertRaisesRegex(ValueError, "同名"):
            await self.service.submit(**{**args, "tool_call_id": "other"})
        with self.assertRaisesRegex(ValueError, "标识冲突"):
            await self.service.submit(**{**args, "name": "different"})
        with self.assertRaisesRegex(ValueError, "会话名称"):
            await self.service.submit(**{**args, "tool_call_id": "escape", "name": "../escape"})
        root = await self.service.submit(**{**args, "tool_call_id": "root", "mode": "root"})
        self.assertEqual((root["path"], root["root_thread_id"]), ("/root", root["thread_id"]))
        self.assertEqual(self.db.query(AgentSessionRelation).count(), 1)
        self.assertEqual((await self.service.inspect_turns([root["turn_id"]]))[0]["thread_id"], root["thread_id"])
        self.assertEqual((await self.service.inspect_inputs([root["input_id"]]))[0]["thread_id"], root["thread_id"])

        with self.assertRaises(ValueError):
            await update_thread(
                self.session, uid="u", thread_id="caller", fields={"project_id"}, title=None, metadata=None,
            )
        self.assertEqual(self.db.query(AgentSession).filter_by(thread_id=task["thread_id"]).one().project_id, "project-1")
        self.assertEqual(self.db.query(AgentSession).filter_by(thread_id=root["thread_id"]).one().project_id, "project-1")

    async def test_specialist_collects_parallel_results_across_trees_once(self):
        self.db.add(Agent(slug="general", backend_id="LeaderAgent", name="通用", internal_only=False))
        self.db.commit()
        planner = await self.create()
        runs = AgentRunRepository(self.session)
        await runs.set_running(planner["run_id"], worker_id="planner")
        sender = CollaborationService("u", planner["thread_id"], planner["run_id"])
        local = await sender.submit(name="check", tool_call_id="check", description="核对数据")
        with self.assertRaisesRegex(ValueError, "不可公开运行"):
            await sender.submit(name="private", mode="root", tool_call_id="private", description="内部角色")
        other = await sender.submit(
            name="sources", mode="root", agent_slug="general", tool_call_id="sources", description="查找来源",
        )
        self.assertEqual(local["root_thread_id"], "caller")
        self.assertEqual(other["root_thread_id"], other["thread_id"])
        ids = [local["input_id"], other["input_id"]]
        await runs.suspend_for_turns(planner["run_id"], "planner", [{"id": "collect", "mode": "all", "input_ids": ids}])
        await release_sandbox(self.db, planner["run_id"])

        async def complete(task, text):
            run = await runs.set_running(task["run_id"], worker_id="worker")
            output = Message(agent_session_id=run.agent_session_id, agent_run_id=run.id, role="assistant", content=text)
            self.db.add(output)
            self.db.flush()
            await runs.set_output_message(run_id=run.id, worker_id="worker", output_message_id=output.id)
            await runs.set_agent_terminal(run.id, worker_id="worker", status="completed")
            self.db.commit()

        turns = AgentTurnRepository(self.session)
        waiting = planner["turn_id"]
        self.assertEqual(await turns.cooperation_waiters("turn-a"), [])
        await complete(local, "数据已核对")
        self.assertEqual(await turns.cooperation_waiters(local["turn_id"]), [waiting])
        self.assertIsNone(await recover_wait(self.session, waiting))
        await complete(other, "来源已确认")
        self.assertEqual(await turns.cooperation_waiters(other["turn_id"]), [waiting])
        successor = await recover_wait(self.session, waiting)
        self.db.commit()
        self.assertEqual(successor.run_metadata["resume"]["answers"], {"collect": True})
        self.assertIsNone(await recover_wait(self.session, waiting))
        await runs.set_running(successor.id, worker_id="resumed")
        result = await CollaborationService("u", planner["thread_id"], successor.id).inspect_inputs(ids)
        self.assertEqual([item["result"] for item in result], ["数据已核对", "来源已确认"])

    async def wait_for_child(self, *, deadline=None):
        self.parent.agent_status = "pending"
        self.db.commit()
        runs = AgentRunRepository(self.session)
        await runs.set_running("run-a", worker_id="owner")
        first = await self.create()
        groups = [{"id": "one", "mode": "all", "input_ids": [first["input_id"]]}]
        if deadline:
            groups[0]["deadline"] = deadline.isoformat()
            groups.append({"id": "two", "mode": "any", "turn_ids": [first["turn_id"]]})
        settlement = await save_message_from_langgraph_state(
            thread_id="caller", run_id="run-a", worker_id="owner", context=SimpleNamespace(uid="u"),
            checkpoint=SimpleNamespace(values={"messages": []}), db=self.session,
            interrupt_chunks=[{"status": "waiting_for_turns", "groups": groups}],
        )
        self.assertEqual(settlement.status, "interrupted")
        self.assertEqual(await AgentTurnRepository(self.session).cooperation_waiters(first["turn_id"]), ["turn-a"])
        self.assertIsNone(await runs.agent_run_execution_repo.get_active_execution("run-a"))
        self.assertIsNone(self.parent.output_message_id)
        self.assertEqual((await runs.get_latest_active_for_thread(uid="u", thread_id="caller")).id, "run-a")
        self.assertIsNone(await runs.get_pending_interaction_run(uid="u", thread_id="caller"))
        await release_sandbox(self.db, self.parent.id)
        return first

    async def test_resume_after_child_failure_replays_existing_input_and_rejects_old_caller(self):
        first = await self.wait_for_child()
        self.assertIsNone(await recover_wait(self.session, "turn-a"))
        runs = AgentRunRepository(self.session)
        await runs.set_running(first["run_id"], worker_id="child")
        await runs.set_agent_terminal(first["run_id"], worker_id="child", status="failed")
        successor = await recover_wait(self.session, "turn-a")
        self.db.commit()
        self.assertEqual((successor.turn_id, successor.created_by_run_id), ("turn-a", "run-a"))
        self.assertEqual(self.parent.run_metadata["next_run_id"], successor.id)
        self.assertEqual(successor.run_metadata["resume"]["answers"], {"one": True})
        self.assertEqual(self.db.get(AgentTurn, "turn-a").current_run_id, successor.id)
        self.assertIsNone(await recover_wait(self.session, "turn-a"))
        with self.assertRaises(ValueError):
            await self.create()
        await runs.set_running(successor.id, worker_id="new")
        replay = await CollaborationService("u", "caller", successor.id).submit(
            tool_call_id="tool-1", agent_slug="search", description="调查资料",
        )
        self.assertEqual(replay["input_id"], first["input_id"])
        self.assertEqual(self.db.query(AgentSessionRelation).count(), 1)
        self.enqueue.assert_awaited_once()

    async def test_timeout_only_answers_the_expired_group(self):
        deadline = datetime.now(UTC) + timedelta(minutes=1)
        first = await self.wait_for_child(deadline=deadline)
        self.assertIsNone(await recover_wait(self.session, "turn-a", now=deadline - timedelta(seconds=1)))
        successor = await recover_wait(self.session, "turn-a", now=deadline)
        self.assertEqual(successor.run_metadata["resume"]["answers"], {"one": False})
        self.assertEqual(self.db.get(AgentTurn, first["turn_id"]).status, "running")

    async def test_cancelled_wait_cannot_resume_even_after_deadline(self):
        deadline = datetime.now(UTC) + timedelta(minutes=1)
        await self.wait_for_child(deadline=deadline)
        await AgentRunRepository(self.session).request_cancel("run-a")
        self.assertIsNone(await recover_wait(self.session, "turn-a", now=deadline))
        turn = self.db.get(AgentTurn, "turn-a")
        self.assertEqual(turn.status, "cancel_requested")
        self.assertEqual(turn.waitpoint["kind"], "cooperation")

    async def test_cancelled_parent_preserves_accepted_input_in_busy_child(self):
        first = await self.create()
        queued = await self.service.submit(tool_call_id="later", thread_id=first["thread_id"], description="继续")
        runs = AgentRunRepository(self.session)
        await runs.request_cancel("run-a")
        self.db.commit()
        with patch.object(scheduler, "session_context", collaboration_service.session_context):
            self.assertIsNone(await scheduler.dispatch_next_queued_request(first["thread_id"]))
        request = self.db.get(AgentInput, queued["input_id"])
        self.assertEqual(request.status, "queued")
        self.assertEqual(request.content, "继续")
        self.assertIsNone(self.db.query(Message).filter_by(request_id=queued["input_id"]).first())
        self.enqueue.assert_awaited_once()

    async def test_enqueue_outage_preserves_the_delegation_and_its_turn(self):
        self.enqueue.side_effect = ConnectionError("queue unavailable")
        receipt = await self.create()
        self.assertEqual(receipt, await self.create())
        self.assertEqual(self.db.get(AgentRun, receipt["run_id"]).agent_status, "pending")
        self.assertEqual(self.db.get(AgentTurn, receipt["turn_id"]).current_run_id, receipt["run_id"])
