"""会话 API 的排队、拒绝、转向和取消。"""

from backend.infrastructure.database.models import AgentInput, AgentRun, AgentSession, Message, User
from test.support.sqlite import SQLiteChatTestCase


class DispatchHTTPTest(SQLiteChatTestCase):
    async def asyncSetUp(self):
        import httpx
        from fastapi import FastAPI

        from backend.api.dependencies.auth import get_current_user
        from backend.api.router.controller_v1.agents import public_agents_router
        from backend.infrastructure.database import get_db

        self.session.add_all([
            AgentSession(id=i, uid="user-1", thread_id=t, agent_id="leader", title=t,
                         config_snapshot={"backend_id": "leader-backend", "model_spec": "test:initial", "tool_approval_mode": "default"})
            for i, t in enumerate(("t", "other"), 1)
        ])
        self.session.flush()
        self.session.add(AgentRun(id="r", agent_session_id=1, thread_id="t", uid="user-1",
                                  agent_id="leader", agent_status="running", run_metadata={"config_snapshot": {"backend_id": "leader-backend", "model_spec": "test:initial"}}))
        self.session.commit()
        user = self.session.get(User, 1)
        self.session.expunge(user)
        app = FastAPI()
        app.include_router(public_agents_router)
        app.dependency_overrides[get_current_user] = lambda: user
        app.dependency_overrides[get_db] = lambda: self.db
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test/v1/agents/sessions/t/",
        ))
        self.message = {"type": "agent.session.input.message", "input": [
            {"role": "user", "content": [{"type": "input_text", "text": "hello"}]},
        ]}

    async def post(self, event, key):
        return await self.client.post("events", headers={"Idempotency-Key": key}, json={"events": [event]})

    async def test_input_overrides_never_change_session_defaults_or_other_queued_inputs(self):
        thread = "http://test/v1/agents/sessions/t"
        defaults = {"model_spec": "test:selected", "skills": ["demo"], "preload_skills": ["demo"]}
        updated = await self.client.post(thread, json={"config_snapshot": defaults})
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["config_snapshot"], defaults)
        self.assertEqual(updated.json()["metadata"], {})
        for key in ("backend_id", "tool_approval_mode", "system_prompt"):
            denied = await self.client.post(thread, json={"config_snapshot": {key: "injected"}})
            self.assertEqual(denied.status_code, 422)
        options = {"model": "test:initial", "skills": [], "preload_skills": [], "tool_approval_mode": "always_trust"}
        first = await self.post({**self.message, "options": options}, "once")
        second = await self.post(self.message, "unchanged")
        self.assertEqual((first.status_code, second.status_code), (202, 202))
        single, inherited = [
            self.session.get(AgentInput, response.json()["input_id"]).agent_request_config["config_snapshot"]
            for response in (first, second)
        ]
        self.assertEqual(single["model_spec"], "test:initial")
        self.assertEqual(single["skills"], [])
        self.assertEqual(single["tool_approval_mode"], "always_trust")
        self.assertEqual({name: inherited[name] for name in defaults}, defaults)
        self.assertEqual(inherited["tool_approval_mode"], "default")
        all_available = await self.post({**self.message, "options": {"skills": None}}, "all")
        self.assertEqual(all_available.status_code, 202, all_available.text)
        request = self.session.get(AgentInput, all_available.json()["input_id"])
        self.assertIsNone(request.agent_request_config["config_snapshot"]["skills"])
        changed = await self.client.post(thread, json={"config_snapshot": {"model_spec": "test:initial"}})
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(changed.json()["config_snapshot"], {**defaults, "model_spec": "test:initial"})
        self.assertEqual(inherited["model_spec"], "test:selected")

    async def test_invalid_commands_leave_no_input(self):
        for key in (" ", "x" * 129):
            self.assertEqual((await self.post(self.message, key)).status_code, 422)
        for data in ([], [self.message], [self.message, self.message]):
            headers = {} if len(data) == 1 else {"Idempotency-Key": "key"}
            response = await self.client.post("events", json={"events": data}, headers=headers)
            self.assertEqual(response.status_code, 422)
        for extra in ({"options": {"mode": "queue"}}, {"agent_id": "untrusted"}):
            self.assertEqual((await self.post(self.message | extra, "key")).status_code, 422)
        self.assertEqual(self.session.query(AgentInput).count(), 0)

    async def test_busy_session_persists_one_queued_input_per_key_and_rejects_on_request(self):
        for _ in range(2):
            response = await self.post(self.message, "message")
            self.assertEqual(response.status_code, 202, response.text)
            self.assertEqual(response.json()["status"], "queued")
        queued = self.session.query(AgentInput).one()
        self.assertEqual((queued.thread_id, queued.agent_id, queued.dispatch_policy), ("t", "leader", "enqueue"))
        self.assertEqual(queued.request_id, response.json()["input_id"])
        self.assertEqual((await self.client.get("queue")).json()["requests"][0]["content"], "hello")
        self.assertEqual((await self.client.get(f"inputs/{queued.request_id}")).json()["content"], "hello")
        rejected = await self.post(self.message | {"options": {"mode": "reject"}}, "reject")
        self.assertEqual(rejected.status_code, 202, rejected.text)
        self.assertEqual(rejected.json()["status"], "rejected")
        self.assertIsNone(rejected.json()["run_id"])
        self.assertEqual(self.session.get(AgentInput, rejected.json()["request_id"]).status, "rejected")
        self.assertEqual(self.session.query(Message).count(), 0)

    async def test_queue_control_is_scoped_to_the_session(self):
        response = await self.post(self.message, "message")
        self.assertEqual(response.status_code, 202, response.text)
        key = response.json()["input_id"]
        cancel = {"type": "agent.session.input.cancel_input", "input_id": key}
        for path in (f"inputs/{key}", f"events?input_id={key}"):
            self.assertEqual((await self.client.get(f"../other/{path}")).status_code, 404)
        foreign = await self.client.post("../other/events", headers={"Idempotency-Key": "cancel"}, json={"events": [cancel]})
        self.assertEqual(foreign.status_code, 404)
        promoted = await self.post({"type": "agent.session.input.promote", "input_id": key}, "promote")
        self.assertEqual(promoted.status_code, 202, promoted.text)
        self.assertEqual(promoted.json()["steering_run_id"], "r")
        blocked = await self.post(cancel, "blocked")
        self.assertEqual(blocked.status_code, 409, blocked.text)
        self.assertEqual(self.session.get(AgentInput, key).status, "queued")
        self.session.get(AgentRun, "r").agent_status = "completed"
        self.session.commit()
        cancelled = await self.post(cancel, "cancel")
        self.assertEqual(cancelled.status_code, 202, cancelled.text)
        self.assertEqual(cancelled.json()["status"], "cancelled")
        self.assertEqual(self.session.get(AgentInput, key).status, "cancelled")
        self.assertEqual(self.session.query(Message).count(), 0)
