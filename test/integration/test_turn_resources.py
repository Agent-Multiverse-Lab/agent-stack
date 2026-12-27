"""通过 HTTP 和真实 SQLite 关系验证会话与轮次投影。"""

import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.api.dependencies.auth import get_current_user
from backend.api.router.agents.management import agent_router
from backend.api.router.public_v1.agents import public_agents_router
from backend.infrastructure.database import get_db
from backend.infrastructure.database.models import (
    Agent,
    AgentInputReceipt,
    AgentRun,
    AgentRunExecution,
    AgentRunRequest,
    AgentSession,
    AgentSessionRelation,
    AgentTurn,
    AnswerFeedback,
    Attachment,
    CooperationEvent,
    Message,
    MessageAttachment,
    Project,
    ToolCall,
)
from test.support.sqlite import AsyncSessionAdapter


class TurnResourceTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        AgentRun.metadata.create_all(engine, tables=[
            model.__table__ for model in (
                Project, AgentSession, AgentSessionRelation, AgentTurn, AgentRun, AgentRunRequest, AgentInputReceipt,
                Message, AnswerFeedback, Attachment, MessageAttachment, ToolCall, Agent, AgentRunExecution, CooperationEvent,
            )
        ])
        self.db = Session(engine, expire_on_commit=False)
        self.addCleanup(self.db.close)
        self.enterContext(patch("backend.services.agent_service.sessions.public_items.get_storage"))
        app = FastAPI()
        app.include_router(public_agents_router)
        app.include_router(agent_router)
        self.user = SimpleNamespace(uid="u", id=1, email="user@example.test")
        app.dependency_overrides[get_current_user] = lambda: self.user
        app.dependency_overrides[get_db] = lambda: AsyncSessionAdapter(self.db)
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ))
        self.path = "/v1/agents/sessions/thread/turns"
        self.start = datetime(2026, 1, 1, tzinfo=UTC)
        for index, thread_id, uid in [(1, "thread", "u"), (2, "other", "u"), (3, "foreign", "v")]:
            self.db.add(AgentSession(id=index, uid=uid, thread_id=thread_id, agent_id="leader", title="chat"))
        self.db.flush()
        self.first = self.add_turn("a", "first", 1)
        self.second = self.add_turn("b", "last", 2)
        self.db.add(AgentRun(
            id="earlier", turn_id="b", uid="u", agent_session_id=1, thread_id="thread", agent_id="leader",
            run_type="chat", agent_status="yielded", started_at=self.start, created_at=self.start,
        ))
        self.db.add(Message(id=3, role="assistant", content="partial", agent_session_id=1, agent_run_id="earlier"))
        self.db.commit()

    def add_turn(self, key, run_id, message_id):
        end = self.start + timedelta(minutes=2)
        turn = AgentTurn(
            id=key, agent_session_id=1, status="completed", created_at=self.start,
            finished_at=end, current_run_id=run_id, result_run_id=run_id,
        )
        run = AgentRun(
            id=run_id, uid="u", thread_id="thread", agent_session_id=1, turn_id=key, agent_id="leader",
            agent_status="completed", run_metadata={"private": "hidden"}, output_message_id=message_id,
            started_at=self.start + timedelta(minutes=1), finished_at=end, created_at=self.start + timedelta(minutes=1),
        )
        message = Message(
            id=message_id, role="assistant", agent_session_id=1, agent_run_id=run_id,
            content=run_id, operation_id="call", execution_status="completed",
            usage={"input_tokens": 2, "output_tokens": 3, "total_tokens": 5},
        )
        self.db.add_all([turn, run, message])
        return turn

    async def test_only_result_pointer_owns_output_and_latest_audit_counts_once(self):
        self.db.add_all([
            Message(id=4, agent_session_id=1, agent_run_id="last", message_type="model_audit",
                    role="assistant", operation_id="call", execution_status="completed",
                    usage={"input_tokens": 3, "output_tokens": 4, "total_tokens": 7}),
            Message(id=5, agent_session_id=1, agent_run_id="earlier", message_type="model_audit",
                    role="assistant", operation_id="call", execution_status="completed",
                    usage={"input_tokens": True, "output_tokens": 1, "total_tokens": 2}),
        ])
        self.db.commit()
        response = await self.client.get(self.path + "/b")
        self.assertEqual(200, response.status_code, response.text)
        data = response.json()
        self.assertEqual(["earlier", "last"], [item["run_id"] for item in data["runs"]])
        self.assertEqual(data["output"]["content"], "last")
        self.assertFalse(data["output"]["is_model_operation"])
        self.assertIsNone(data["output"]["usage"])
        self.assertNotIn("private", response.text)
        self.assertEqual(data["usage"], {
            "available": True, "complete": False, "operations": 1, "missing_operations": 1,
            "input_tokens": 3, "output_tokens": 4, "total_tokens": 7,
        })
        page = (await self.client.get(self.path + "/b/items?message_limit=1")).json()
        latest, = page["messages"]
        self.assertEqual(latest["message_id"], 4)
        self.assertTrue(latest["is_model_operation"])
        self.assertEqual(latest["usage"]["total_tokens"], 7)
        tail = (await self.client.get(self.path + "/b/items?before_message_id=4")).json()
        older = {item["message_id"]: item for item in tail["messages"]}
        self.assertFalse(older[2]["is_model_operation"])
        self.assertIsNone(older[2]["usage"])
        self.assertTrue(older[5]["is_model_operation"])
        self.assertIsNone(older[5]["usage"])
        self.assertFalse(older[3]["is_model_operation"])
        self.second.result_run_id = None
        self.db.commit()
        self.assertIsNone((await self.client.get(self.path + "/b")).json()["output"])

    async def test_reconciled_intermediate_model_operations_keep_usage_without_owning_output(self):
        self.db.add(Message(
            id=6, agent_session_id=1, agent_run_id="last", message_type="text", role="assistant",
            operation_id="intermediate", execution_status="completed", duration_ms=0,
            usage={"input_tokens": 7, "output_tokens": 3, "total_tokens": 10,
                   "input_token_details": {"cache_read": 2}, "private": "hidden"},
        ))
        self.db.commit()
        turn = (await self.client.get(self.path + "/b")).json()
        self.assertEqual(turn["output"]["message_id"], 2)
        self.assertEqual(turn["usage"]["total_tokens"], 15)
        detail = await self.client.get("/v1/agents/sessions/thread")
        operation = next(m for m in detail.json()["messages"] if m["message_id"] == 6)
        self.assertTrue(operation["is_model_operation"])
        self.assertEqual(operation["duration_ms"], 0)
        self.assertEqual(operation["usage"]["cache_read_tokens"], 2)
        self.assertNotIn("hidden", detail.text)

    async def test_result_message_cannot_be_borrowed_from_other_run(self):
        self.db.get(AgentRun, "last").output_message_id = 1
        self.db.commit()
        self.assertEqual(409, (await self.client.get(self.path + "/b")).status_code)

    async def test_session_history_excludes_internal_run_configuration(self):
        for path in ("/v1/agents/sessions/thread", "/v1/agents/sessions/thread/items"):
            response = await self.client.get(path)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertNotIn("hidden", response.text)

    async def test_cursor_order_scope_and_deleted_session(self):
        for order, keys in (("asc", "ab"), ("desc", "ba")):
            page = (await self.client.get(self.path, params={"order": order, "limit": 1})).json()
            self.assertEqual((page["last_id"], page["has_more"]), (keys[0], True))
            tail = (await self.client.get(self.path, params={"order": order, "limit": 1, "after": keys[0]})).json()
            self.assertEqual((tail["first_id"], tail["has_more"]), (keys[1], False))
        for thread in ("other", "foreign"):
            self.assertEqual(404, (await self.client.get(f"/v1/agents/sessions/{thread}/turns/b")).status_code)
        self.assertEqual(400, (await self.client.get("/v1/agents/sessions/other/turns?after=b")).status_code)
        self.assertEqual(404, (await self.client.get("/v1/agents/sessions/foreign/turns")).status_code)
        self.db.get(AgentSession, 1).deleted_at = self.start
        self.db.commit()
        self.assertEqual(404, (await self.client.get(self.path + "/b")).status_code)

    async def test_history_page_is_scoped_to_turn(self):
        page = (await self.client.get(self.path + "/b/items?message_limit=1")).json()
        self.assertEqual([item["content"] for item in page["messages"]], ["last"])
        self.assertEqual(page["next_before_message_id"], 2)
        tail = (await self.client.get(self.path + "/b/items?before_message_id=2")).json()
        self.assertEqual([item["content"] for item in tail["messages"]], ["partial"])
        self.assertEqual(400, (await self.client.get(self.path + "/b/items?before_message_id=1")).status_code)

    async def command(self, action, *, session="thread", key=None, **data):
        event = {"type": f"agent.session.input.{action}", **data}
        return await self.client.post(
            f"/v1/agents/sessions/{session}/events", json={"events": [event]},
            headers={"Idempotency-Key": key or action},
        )

    def wait_for_answer(self):
        self.second.status = "waiting"
        self.second.finished_at = self.second.result_run_id = None
        self.second.waitpoint = {"kind": "human", "run_id": "last", "id": "ask"}
        run = self.db.get(AgentRun, "last")
        run.agent_status = "interrupted"
        run.run_metadata = {"model_spec": "test:model", "interrupt": {"name": "ask_user", "questions": [
            {"question_id": "q", "question": "继续？", "options": [{"label": "继续", "value": "yes"}]},
        ]}}
        self.db.commit()

    def make_member(self):
        member = self.db.get(AgentSession, 1)
        member.cooperation_path = "/root/editor"
        member.tree_root_thread_id = "other"
        member.agent_session_metadata = {"model_spec": "test:editor"}
        self.db.add(Agent(slug="leader", backend_id="LeaderAgent", name="编辑", internal_only=True))
        edge = AgentSessionRelation(uid="u", parent_agent_session_id=2, child_agent_session_id=1, created_by_run_id="first")
        self.db.add(edge)
        self.db.commit()
        self.enterContext(patch("backend.api.router.public_v1.agents.events.config", enable_run_queue=True))
        return edge

    async def test_session_resources_follow_active_ownership_at_any_depth(self):
        url = "/v1/agents/sessions/thread"
        paths = ("/runs/last", "/items", "/turns", "/turns/b", "/turns/b/items", "/cooperation", "/queue")
        for path in paths:
            response = await self.client.get(url + path)
            self.assertEqual(200, response.status_code, path)

        edge = self.make_member()
        for path in paths:
            response = await self.client.get(url + path)
            self.assertEqual(200, response.status_code, path)
        tree = (await self.client.get(url + "/cooperation")).json()
        self.assertEqual(tree["root_thread_id"], "other")
        self.assertEqual(tree, (await self.client.get("/v1/agents/sessions/other/cooperation")).json())
        edge.deleted_at = self.start
        self.db.commit()
        for path in paths:
            response = await self.client.get(url + path, params={"scope": "tree"})
            self.assertEqual(404, response.status_code, path)

    async def test_member_history_and_input_require_an_active_owned_branch(self):
        edge = self.make_member()
        url = "/v1/agents/sessions/thread"
        detail = await self.client.get(url)
        self.assertEqual(200, detail.status_code, detail.text)
        self.assertTrue(any(row["content"] == "last" for row in detail.json()["messages"]))
        self.assertEqual(404, (await self.client.get("/v1/agents/sessions/foreign")).status_code)
        tree = (await self.client.get("/v1/agents/sessions/other/cooperation")).json()
        self.assertCountEqual([row["thread_id"] for row in tree["sessions"]], ["other", "thread"])
        child = next(row for row in tree["sessions"] if row["thread_id"] == "thread")
        self.assertEqual((child["parent_thread_id"], child["agent_id"]), ("other", "leader"))
        self.assertFalse(tree["stopped"])
        self.assertFalse(child["has_pending_input"])
        payload = {"input": [{"role": "user", "content": [{"type": "input_text", "text": "继续编辑"}]}]}
        with patch("backend.services.agent_service.execution.requests.get_enabled_model", return_value=SimpleNamespace(
            model_ref="test:editor",
        )) as resolve, patch("backend.services.agent_service.execution.requests.enqueue_agent_run") as enqueue:
            response = await self.command("message", **payload)
            self.assertEqual(202, response.status_code, response.text)
            self.assertEqual(resolve.await_args.args[1], "test:editor")
            self.assertEqual(202, (await self.command("message", **payload)).status_code)
            enqueue.assert_awaited_once()
        edge.deleted_at = self.start
        self.db.commit()
        self.assertEqual(404, (await self.client.get(url)).status_code)
        self.assertEqual(404, (await self.command("message", key="detached", **payload)).status_code)

    async def test_member_stream_checks_access_and_run_before_reading_from_cursor(self):
        edge = self.make_member()
        url = "/v1/agents/sessions/thread/events"
        stream = url + "?run_id=last"

        async def frames(*args, **kwargs):
            yield 'id: 4-1\ndata: {"type":"agent.session.turn.completed","run_id":"last"}\n\n'

        self.enterContext(patch.object(AsyncSessionAdapter, "close", AsyncMock(), create=True))
        source = self.enterContext(patch(
            "backend.api.router.public_v1.agents.events.run_service.stream_agent_run_events", side_effect=frames,
        ))
        response = await self.client.get(stream, headers={"Last-Event-ID": "last:4-0"})
        self.assertEqual(200, response.status_code, response.text)
        self.assertIn("id: 4-1", response.text)
        source.assert_called_once_with(run_id="last", current_uid="u", thread_id="thread", after_id="4-0")
        self.assertEqual(400, (await self.client.get(stream, headers={"Last-Event-ID": "first:4-0"})).status_code)
        package = "backend.api.router.public_v1.agents"
        with patch(f"{package}.events.session_events", side_effect=frames) as session_source:
            response = await self.client.get(url, headers={"Last-Event-ID": "last:4-0"})
            self.assertEqual(200, response.status_code, response.text)
            session_source.assert_called_once_with("u", "thread", "last", "4-0")
        with (
            patch(f"{package}.controllers.queue.get_request_view", return_value=SimpleNamespace(thread_id="thread")),
            patch(f"{package}.events.request_queue_service.stream_request_events", side_effect=frames) as inputs,
        ):
            self.assertEqual(200, (await self.client.get(url + "?input_id=q")).status_code)
            self.assertEqual(404, (await self.client.get(url.replace("thread", "other") + "?input_id=q")).status_code)
            inputs.assert_called_once_with(request_id="q", current_uid="u")
        for path in (url + "?input_id=unknown", stream.replace("thread", "other"), stream.replace("thread", "foreign")):
            self.assertEqual(404, (await self.client.get(path)).status_code, path)
        edge.deleted_at = self.start
        self.db.commit()
        self.assertEqual(404, (await self.client.get(stream)).status_code)
        source.assert_called_once()

    async def test_steering_an_active_member_uses_its_bound_model(self):
        self.make_member()
        self.second.status = "running"
        self.second.finished_at = self.second.result_run_id = None
        run = self.db.get(AgentRun, "last")
        run.agent_status, run.run_type = "running", "subagent"
        run.finished_at = None
        run.run_metadata = {"model_spec": "test:running"}
        self.db.commit()
        with patch("backend.services.agent_service.execution.requests.get_enabled_model", return_value=SimpleNamespace(
            model_ref="test:running",
        )) as resolve:
            response = await self.command(
                "message", input=[{"role": "user", "content": [{"type": "input_text", "text": "先核对来源"}]}],
                options={"mode": "steer"},
            )
        self.assertEqual(202, response.status_code, response.text)
        self.assertEqual(resolve.await_args.args[1], "test:running")
        pending = self.db.query(AgentRunRequest).one()
        self.assertEqual((pending.thread_id, pending.dispatch_policy, pending.status), ("thread", "steer", "queued"))

    async def test_cancel_checks_root_only_when_provided(self):
        self.make_member()
        self.wait_for_answer()
        self.db.get(AgentRun, "last").run_type = "subagent"
        self.db.commit()
        payload = {"turn_id": "b", "expected_run_id": "last"}
        for extra in ({"root_thread_id": "foreign"}, {"root_thread_id": "thread"}):
            self.assertEqual(404, (await self.command("cancel", **payload, **extra)).status_code)
        result = await self.command("cancel", **payload)
        self.assertEqual(202, result.status_code, result.text)
        self.assertEqual("cancel_requested", self.second.status)
        self.assertEqual("cancel_requested", result.json()["status"])

    async def test_stop_continue_commands_are_scoped_and_replay_safe(self):
        edge = self.make_member()

        async def control(session, op, key):
            return await self.client.post(
                f"/v1/agents/sessions/{session}/events",
                json={"events": [{"type": f"agent.session.tree.{op}"}]},
                headers={"Idempotency-Key": key},
            )

        self.assertEqual(404, (await control("foreign", "stop", "stop")).status_code)
        stopped = await control("thread", "stop", "stop")
        self.assertEqual(202, stopped.status_code, stopped.text)
        self.assertTrue(stopped.json()["stopped"])
        self.assertTrue((await self.client.get("/v1/agents/sessions/other/cooperation")).json()["stopped"])
        self.assertEqual(409, (await control("thread", "continue", "stop")).status_code)
        resumed = await control("other", "continue", "restart")
        self.assertEqual(202, resumed.status_code, resumed.text)
        self.assertFalse(resumed.json()["stopped"])
        self.assertEqual(stopped.json(), (await control("thread", "stop", "stop")).json())
        self.assertFalse((await self.client.get("/v1/agents/sessions/other/cooperation")).json()["stopped"])

        edge.deleted_at = self.start
        self.db.commit()
        self.assertEqual(404, (await control("thread", "stop", "detached")).status_code)

    async def test_answer_requires_an_accessible_session_and_live_waitpoint(self):
        self.wait_for_answer()
        self.db.get(AgentRun, "last").run_type = "subagent"
        self.db.get(AgentSession, 1).cooperation_path = "/root/search"
        self.db.get(AgentSession, 1).tree_root_thread_id = "other"
        self.db.add(AgentSession(id=4, uid="u", agent_id="leader", title="unrelated", thread_id="unrelated"))
        edge = AgentSessionRelation(uid="u", parent_agent_session_id=2, child_agent_session_id=1, created_by_run_id="first")
        self.db.add(edge)
        self.db.commit()
        self.enterContext(patch("backend.api.router.public_v1.agents.events.config", enable_run_queue=True))
        enqueue = self.enterContext(patch("backend.services.agent_service.execution.runs.enqueue_agent_run"))
        url = "/v1/agents/sessions/other/cooperation"
        self.assertEqual(404, (await self.client.get("/v1/agents/sessions/foreign/cooperation")).status_code)
        response = await self.client.get(url)
        self.assertEqual(200, response.status_code, response.text)
        child = response.json()["sessions"][1]
        self.assertEqual((child["thread_id"], child["turn_id"], child["run_id"]), ("thread", "b", "last"))
        self.assertNotIn("model_spec", response.text)
        question = child["pending_interaction"]
        self.assertEqual("继续？", question["questions"][0]["question"])
        payload = {
            "expected_run_id": child["run_id"], "waitpoint_id": question["waitpoint_id"],
            "turn_id": child["turn_id"], "key": "answer-child", "response": {"type": "answer", "answers": {"q": "yes"}},
        }
        for extra in ({"root_thread_id": "foreign"}, {"root_thread_id": "unrelated"}):
            self.assertEqual(404, (await self.command("resume", **payload, **extra)).status_code)
        result = await self.command("resume", **payload)
        self.assertEqual(202, result.status_code, result.text)
        self.assertEqual(result.json()["turn_id"], "b")
        self.assertIsNone((await self.client.get(url)).json()["sessions"][1]["pending_interaction"])
        self.assertEqual(result.json()["run_id"], (await self.command("resume", **payload)).json()["run_id"])
        edge.deleted_at = self.start
        self.db.commit()
        self.assertEqual(404, (await self.client.get("/v1/agents/sessions/thread/cooperation")).status_code)
        self.assertEqual(404, (await self.command("resume", **payload)).status_code)
        enqueue.assert_awaited_once_with(result.json()["run_id"])

    async def test_resume_checks_waitpoint_and_replays_once(self):
        self.wait_for_answer()
        self.enterContext(patch("backend.api.router.public_v1.agents.events.config", enable_run_queue=True))
        enqueue = self.enterContext(patch("backend.services.agent_service.execution.runs.enqueue_agent_run"))
        payload = {
            "turn_id": "b", "expected_run_id": "last", "waitpoint_id": "ask", "key": "answer",
            "response": {"type": "answer", "answers": {"q": "yes"}},
        }
        stale = {**payload, "waitpoint_id": "stale"}
        self.assertEqual(409, (await self.command("resume", **stale)).status_code)
        self.assertEqual(422, (await self.command("resume", **payload, model_spec="other")).status_code)
        result = await self.command("resume", **payload)
        self.assertEqual(202, result.status_code, result.text)
        run_id = result.json()["run_id"]
        self.assertEqual((result.json()["turn_id"], self.second.current_run_id), ("b", run_id))
        self.assertEqual(run_id, (await self.command("resume", **payload)).json()["run_id"])
        self.assertEqual(409, (await self.command("resume", **stale)).status_code)
        enqueue.assert_awaited_once_with(run_id)
        receipt = await self.client.get("/v1/agents/sessions/thread/receipt?idempotency_key=answer")
        self.assertEqual(receipt.status_code, 200, receipt.text)
        self.assertEqual((receipt.json()["run_id"], receipt.json()["turn_id"]), (run_id, "b"))
        self.assertNotIn("intent_hash", receipt.json())
        self.assertEqual(404, (await self.client.get("/v1/agents/sessions/other/receipt?idempotency_key=answer")).status_code)
        conflict = await self.command("cancel", turn_id="b", expected_run_id=run_id, key="answer")
        self.assertEqual(409, conflict.status_code)
        cancel = await self.command("cancel", turn_id="b", expected_run_id="last")
        self.assertEqual(409, cancel.status_code)
        self.assertEqual("pending", self.db.get(AgentRun, run_id).agent_status)

    async def test_resume_replay_after_assigning_a_turn_to_an_ungrouped_run(self):
        self.wait_for_answer()
        parent = AgentRun(
            id="ungrouped", uid="u", thread_id="other", agent_session_id=2, agent_id="leader",
            agent_status="interrupted", run_type="chat", run_metadata=self.db.get(AgentRun, "last").run_metadata,
        )
        self.db.add(parent)
        self.db.commit()
        self.enterContext(patch("backend.api.router.public_v1.agents.events.config", enable_run_queue=True))
        enqueue = self.enterContext(patch("backend.services.agent_service.execution.runs.enqueue_agent_run"))
        payload = {"session": "other", "expected_run_id": parent.id, "response": {"type": "answer", "answers": {"q": "yes"}}}
        self.assertEqual(404, (await self.command("resume", root_thread_id="foreign", **payload)).status_code)
        first = await self.command("resume", **payload)
        self.assertEqual(202, first.status_code, first.text)
        self.assertTrue(parent.turn_id)
        replay = await self.command("resume", **payload)
        self.assertEqual(202, replay.status_code, replay.text)
        self.assertEqual(first.json()["run_id"], replay.json()["run_id"])
        enqueue.assert_awaited_once_with(first.json()["run_id"])
        conflict = await self.command("resume", key="new", **payload)
        self.assertEqual(409, conflict.status_code)

    async def test_cancel_only_current_run_of_owned_turn(self):
        self.wait_for_answer()
        payload = {"turn_id": "b", "expected_run_id": "last"}
        self.assertEqual(404, (await self.command("cancel", session="other", **payload)).status_code)
        self.assertEqual(409, (await self.command("cancel", turn_id="b", expected_run_id="first")).status_code)
        for _ in range(2):
            result = await self.command("cancel", **payload)
            self.assertEqual(202, result.status_code, result.text)
            self.assertEqual("cancel_requested", result.json()["status"])
        self.assertEqual("cancel_requested", self.second.status)
        self.assertEqual("last", self.second.waitpoint["run_id"])

    async def test_thread_recovers_current_turn_outside_message_page(self):
        self.wait_for_answer()
        result = await self.client.get("/v1/agents/sessions/thread?before_message_id=2&message_limit=1")
        self.assertEqual(200, result.status_code, result.text)
        data = result.json()
        self.assertEqual(data["messages"][0]["content"], "first")
        self.assertEqual(data["pending_interaction"]["created_by_run_id"], "last")
        self.assertIsNone(data["active_run"])
        current = data["thread"]["current_turn"]
        self.assertEqual((current["id"], current["status"]), ("b", "requires_action"))
        self.assertTrue(current["started_at"].startswith("2026-01-01T00:00:00"))
        listing = (await self.client.get("/v1/agents/sessions")).json()
        entry = next(row for row in listing["items"] if row["thread_id"] == "thread")
        self.assertEqual(entry["current_turn"], current)

    async def test_feedback_ownership_final_answer_and_withdrawal(self):
        url = "/v1/agents/sessions/thread/items/2/feedback"
        value = {"rating": "like", "reason": "Clear"}
        for invalid in [
            {"rating": "other"}, {"rating": "like", "reason": "字" * 2001},
            {"rating": "like", "reason": "a\0b"}, {**value, "uid": "v"}, {**value, "content": "hidden"},
        ]:
            self.assertEqual(422, (await self.client.put(url, json=invalid)).status_code)
        for path in (url.replace("thread", "other"), url.replace("/2/", "/3/"), url.replace("/2/", "/999/")):
            self.assertEqual(404, (await self.client.put(path, json=value)).status_code)
            self.assertEqual(404, (await self.client.delete(path)).status_code)
        result = await self.client.put(url, json={**value, "reason": " Clear "})
        self.assertEqual(result.json(), value)
        self.user.uid = "v"
        self.assertEqual(404, (await self.client.put(url, json=value)).status_code)
        self.assertEqual(404, (await self.client.delete(url)).status_code)
        self.assertEqual(404, (await self.client.get("/v1/agents/sessions/thread")).status_code)
        self.user.uid = "u"
        history = (await self.client.get("/v1/agents/sessions/thread")).json()["messages"]
        rows = {row["message_id"]: (row["can_rate"], row["feedback"]) for row in history}
        self.assertEqual(rows, {1: (True, None), 2: (True, value), 3: (False, None)})
        corrected = {"rating": "dislike", "reason": "改" * 2000}
        self.assertEqual((await self.client.put(url, json=corrected)).json(), corrected)
        self.assertEqual(self.db.query(AnswerFeedback).one().reason, corrected["reason"])
        for _ in range(2):
            self.assertEqual(204, (await self.client.delete(url)).status_code)
        self.assertEqual(0, self.db.query(AnswerFeedback).count())

    async def test_feedback_requires_access_to_the_member_session(self):
        edge = self.make_member()
        url = "/v1/agents/sessions/thread/items/2/feedback"
        self.assertEqual(200, (await self.client.put(url, json={"rating": "like"})).status_code)
        edge.deleted_at = self.start
        self.db.commit()
        self.assertEqual(404, (await self.client.put(url, json={"rating": "dislike"})).status_code)
        self.assertEqual(404, (await self.client.delete(url)).status_code)

    async def test_feedback_requires_consistent_completed_result(self):
        url = "/v1/agents/sessions/thread/items/2/feedback"
        run = self.db.get(AgentRun, "last")
        message = self.db.get(Message, 2)
        for entity, attr, invalid in (
            (run, "uid", "v"), (run, "thread_id", "other"), (run, "agent_status", "failed"),
            (run, "output_message_id", 3), (message, "role", "user"), (message, "agent_session_id", 2),
            (message, "agent_run_id", "earlier"), (message, "message_type", "model_audit"),
            (message, "execution_status", "interrupted"), (self.second, "result_run_id", None),
        ):
            with self.subTest(attr=attr):
                original = getattr(entity, attr)
                setattr(entity, attr, invalid)
                self.db.flush()
                self.assertEqual(404, (await self.client.put(url, json={"rating": "like"})).status_code)
                setattr(entity, attr, original)
        self.assertEqual(0, self.db.query(AnswerFeedback).count())

    async def test_feedback_admin_list_is_bounded_and_excludes_conversation(self):
        self.enterContext(patch("backend.services.identity_service.auth.config.admin_emails", "admin@example.test"))
        path = "/agent/settings/answer-feedback"
        target = "/v1/agents/sessions/thread/items/{}/feedback"
        self.assertEqual(403, (await self.client.get(path)).status_code)
        first = {"rating": "like", "reason": ""}
        last = {"rating": "dislike", "reason": "Needs detail"}
        for key, value in ((1, first), (2, last)):
            self.assertEqual(200, (await self.client.put(target.format(key), json=value)).status_code)
        self.user.uid, self.user.email = "v", "admin@example.test"
        self.assertEqual(404, (await self.client.delete(target.format(1))).status_code)
        result = await self.client.get(path, params={"limit": 1})
        self.assertEqual(result.headers["Cache-Control"], "no-store")
        page = result.json()
        self.assertEqual(page["items"], [last])
        self.assertIsInstance(page["next_before"], int)
        second = await self.client.get(path, params={"before": page["next_before"]})
        self.assertEqual(second.json(), {"items": [first], "next_before": None})
        self.assertEqual((await self.client.get(path + "?rating=like")).json(), second.json())
        self.assertEqual(422, (await self.client.get(path + "?limit=101")).status_code)
        self.assertEqual(422, (await self.client.get(path + "?rating=invalid")).status_code)
        self.db.get(AgentSession, 1).deleted_at = self.start
        self.db.commit()
        self.assertEqual((await self.client.get(path)).json(), {"items": [], "next_before": None})
