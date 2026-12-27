"""仅用 SQLite、临时工作区、ASGI 和替身队列，验证应用调用与登录身份隔离。"""

import secrets
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session

from backend.api.main import app
from backend.configs import config
from backend.infrastructure.database import get_db
from backend.infrastructure.database.models import Agent, AgentRun, AgentRunRequest, AgentSession, AgentTurn, AppEndUser, AppKey, Message, ModelProvider, User
from backend.services.identity_service.auth import create_access_token
from test.support.migrations import migration
from test.support.schema import create_test_tables
from test.support.sqlite import AsyncSessionAdapter

MANAGE = "/api/api-apps"
CALL = "/api/app/v1"


class AppTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.object(config, "save_dir", self.enterContext(tempfile.TemporaryDirectory())))
        self.enterContext(patch.object(config, "jwt_secret", secrets.token_hex(32)))
        self.enterContext(patch.object(config, "admin_emails", "two@example.com"))
        self.enterContext(patch.object(config, "enable_run_queue", True))
        self.enterContext(patch("backend.services.agent_service.execution.requests.enqueue_agent_run", new=AsyncMock()))
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        with self.engine.begin() as connection:
            create_test_tables(connection)
        with Session(self.engine) as db, db.begin():
            for uid in ("one", "two"):
                db.add(User(uid=uid, email=f"{uid}@example.com", password_hash="unused"))
            for slug in ("public", "internal"):
                db.add(Agent(slug=slug, name=slug, backend_id="LeaderAgent", internal_only=slug == "internal"))
            db.add(ModelProvider(
                provider_id="offline", name="offline", base_url="https://example.invalid", protocol="openai_compatible",
                is_enabled=True, enabled_models=[{"model_id": "stub", "category": "chat"}],
            ))

        async def database():
            with Session(self.engine, expire_on_commit=False) as session:
                yield AsyncSessionAdapter(session)
                session.commit()

        self.enterContext(patch.dict(app.dependency_overrides, {get_db: database}))
        self.http = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test"))
        self.owner = {"Authorization": "Bearer " + create_access_token(1, "one", "one@example.com", password_hash="unused")}
        self.other = {"Authorization": "Bearer " + create_access_token(2, "two", "two@example.com", password_hash="unused")}
        self.data = {"name": "客服", "agent_id": "public", "model_spec": "offline:stub"}
        self.url, self.key, self.headers = await self.provision("客服")

    async def provision(self, name):
        created = await self.http.post(MANAGE, headers=self.owner, json={**self.data, "name": name})
        self.assertEqual(created.status_code, 201, created.text)
        url = MANAGE + "/" + created.json()["id"]
        member = await self.http.post(url + "/users", headers=self.owner, json={"external_id": "alice"})
        self.assertEqual(member.status_code, 204, member.text)
        response = await self.http.post(url + "/keys", headers=self.owner, json={"name": "生产", "days": 1})
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        key = response.json()
        return url, key["id"], {"X-App-Key": key["secret"], "X-End-User-Id": "alice"}

    async def _input_with_waitpoint(self, *, child=False):
        from backend.infrastructure.database.models import AgentSessionRelation
        from backend.services.agent_service.execution.waitpoints import build_agent_interrupt_message

        headers = {**self.headers, "Idempotency-Key": "session"}
        root = (await self.http.post(CALL + "/sessions", headers=headers, json={})).json()["session_id"]
        inputs = f"{CALL}/sessions/{root}/inputs"
        headers["Idempotency-Key"] = "input"
        denied = await self.http.post(inputs, headers=headers, json={"text": "Task", "tool_approval_mode": "always_trust"})
        self.assertEqual(denied.status_code, 422)
        input_id = (await self.http.post(inputs, headers=headers, json={"text": "Task"})).json()["input_id"]
        with Session(self.engine) as db, db.begin():
            run = db.scalar(select(AgentRun).where(AgentRun.request_id == input_id))
            self.assertEqual(run.run_metadata.get("tool_approval_mode", "default"), "default")
            turn = db.get(AgentTurn, run.turn_id)
            if child:
                run.agent_status, run.error_type = "interrupted", "cooperation_wait"
                turn.status, turn.waitpoint = "waiting", {"kind": "cooperation", "id": run.id, "run_id": run.id}
                session = AgentSession(
                    uid=run.uid, title="Worker", thread_id="worker", tree_root_thread_id=root, agent_id="internal",
                )
                db.add(session)
                db.flush()
                db.add(AgentSessionRelation(
                    uid=run.uid, parent_agent_session_id=run.agent_session_id,
                    child_agent_session_id=session.id, created_by_run_id=run.id,
                ))
                turn = AgentTurn(agent_session_id=session.id)
                db.add(turn)
                db.flush()
                run = AgentRun(
                    id="child-run", turn_id=turn.id, agent_session_id=session.id, uid=run.uid,
                    thread_id=session.thread_id, agent_id="internal", run_type="subagent",
                    created_by_run_id=run.id, run_metadata={"model_spec": "offline:stub"},
                )
                db.add(run)
                turn.current_run_id = run.id
            raw = {"action_requests": [{"name": "execute", "args": {"command": "demo"}}]}
            interrupt = build_agent_interrupt_message(raw, thread_id=run.thread_id, run_id=run.id)
            interrupt.update(interrupt_id="private-checkpoint", hidden="private-data")
            interrupt["questions"][0]["options"][0]["metadata"] = "private-data"
            run.agent_status, run.error_type = "interrupted", "tool_approval"
            run.run_metadata = {**run.run_metadata, "interrupt": interrupt}
            turn.status = "waiting"
            turn.waitpoint = {"kind": "human", "id": "private-checkpoint", "run_id": run.id}
        return f"{inputs}/{input_id}"

    async def test_app_answer_is_scoped_idempotent_and_handles_sequential_waitpoints(self):
        enqueue = self.enterContext(patch("backend.services.agent_service.execution.runs.enqueue_agent_run", new=AsyncMock()))
        path = await self._input_with_waitpoint()
        url = path + "/answers"
        response = await self.http.get(path, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        for secret in ("offline:stub", "private-", "run_id", "thread_id", "uid", "model_spec"):
            self.assertNotIn(secret, response.text)
        state = response.json()
        self.assertEqual(state["status"], "requires_action")
        pending = state["pending_interaction"]
        self.assertEqual((pending["source"], pending["name"]), ("agent", "tool_approval"))
        question, = pending["questions"]
        self.assertEqual(question["tool_name"], "execute")
        self.assertIn("demo", question["question"])
        key = question["question_id"]
        body = {"waitpoint_id": pending["waitpoint_id"], "answers": {key: "reject"}}
        headers = {**self.headers, "Idempotency-Key": "answer"}
        _, _, other = await self.provision("另一应用")
        await self.http.post(self.url + "/users", headers=self.owner, json={"external_id": "bob"})
        for outsider in (other, {**self.headers, "X-End-User-Id": "bob"}):
            self.assertEqual((await self.http.get(path, headers=outsider)).status_code, 404)
            denied = await self.http.post(url, headers={**outsider, "Idempotency-Key": "other"}, json=body)
            self.assertEqual(denied.status_code, 404)
        for injected in (
            {"model_spec": "other:model"}, {"tool_approval_mode": "always_trust"}, {"run_id": "other"},
            {"answers": {}}, {"answers": {key: True}}, {"answers": {key: "edit"}},
            {"answers": {key: "approve", "extra": "yes"}},
        ):
            self.assertEqual((await self.http.post(url, headers=headers, json={**body, **injected})).status_code, 422)
        self.assertEqual((await self.http.post(url, headers=self.headers, json=body)).status_code, 422)
        stale = await self.http.post(url, headers=headers, json={**body, "waitpoint_id": "a" * 64})
        self.assertEqual(stale.status_code, 409)
        with patch.object(config, "enable_run_queue", False):
            self.assertEqual((await self.http.post(url, headers=headers, json=body)).status_code, 503)
        enqueue.assert_not_awaited()
        for _ in range(2):
            accepted = await self.http.post(url, headers=headers, json=body)
            self.assertEqual(accepted.status_code, 202, accepted.text)
            self.assertEqual(accepted.json(), {"input_id": state["input_id"]})
        self.assertEqual((await self.http.post(url, headers=headers, json={**body, "answers": {key: "approve"}})).status_code, 409)
        enqueue.assert_awaited_once()
        self.assertEqual((await self.http.get(path, headers=self.headers)).json()["status"], "queued")
        with Session(self.engine) as db, db.begin():
            run = db.scalar(select(AgentRun).where(AgentRun.run_type == "resume"))
            self.assertEqual(run.run_metadata["resume"]["answers"], body["answers"])
            self.assertEqual(run.run_metadata["model_spec"], "offline:stub")
            self.assertEqual(run.run_metadata["tool_approval_mode"], "default")
            turn = db.get(AgentTurn, run.turn_id)
            run.agent_status = "interrupted"
            run.run_metadata = {**run.run_metadata, "interrupt": {
                "name": "ask_user", "interrupt_id": "second",
                "questions": [{"question_id": "color", "question": "Color?", "options": [{"label": "Blue", "value": "blue"}]}],
            }}
            turn.status, turn.waitpoint = "waiting", {"kind": "human", "id": "second", "run_id": run.id}
        next_action = (await self.http.get(path, headers=self.headers)).json()["pending_interaction"]
        self.assertEqual(next_action["name"], "ask_user")
        self.assertNotEqual(next_action["waitpoint_id"], body["waitpoint_id"])
        headers["Idempotency-Key"] = "second-answer"
        self.assertEqual((await self.http.post(url, headers=headers, json=body)).status_code, 409)
        second = {"waitpoint_id": next_action["waitpoint_id"], "answers": {"color": "blue"}}
        self.assertEqual((await self.http.post(url, headers=headers, json=second)).status_code, 202)
        self.assertEqual(enqueue.await_count, 2)

    async def test_app_answer_and_status_require_the_original_message_receipt(self):
        from backend.infrastructure.database.models import AgentInputReceipt

        enqueue = self.enterContext(patch("backend.services.agent_service.execution.runs.enqueue_agent_run", new=AsyncMock()))
        path = await self._input_with_waitpoint()
        pending = (await self.http.get(path, headers=self.headers)).json()["pending_interaction"]
        with Session(self.engine) as db, db.begin():
            db.scalar(select(AgentInputReceipt).where(AgentInputReceipt.event_type == "message")).event_type = "resume"
        self.assertEqual((await self.http.get(path, headers=self.headers)).status_code, 404)
        result = await self.http.post(
            path + "/answers", headers={**self.headers, "Idempotency-Key": "answer"},
            json={"waitpoint_id": pending["waitpoint_id"], "answers": {pending["questions"][0]["question_id"]: "reject"}},
        )
        self.assertEqual(result.status_code, 404)
        enqueue.assert_not_awaited()

    async def test_app_answer_follows_only_the_inputs_own_delegation_chain(self):
        enqueue = self.enterContext(patch("backend.services.agent_service.execution.runs.enqueue_agent_run", new=AsyncMock()))
        path = await self._input_with_waitpoint(child=True)
        pending = (await self.http.get(path, headers=self.headers)).json()["pending_interaction"]
        self.assertEqual(pending["source"], "subagent")
        headers = {**self.headers, "Idempotency-Key": "task-answer"}
        key = pending["questions"][0]["question_id"]
        body = {"waitpoint_id": pending["waitpoint_id"], "answers": {key: "approve"}}
        with Session(self.engine) as db, db.begin():
            child = db.get(AgentRun, "child-run")
            parent, child.created_by_run_id = child.created_by_run_id, "unrelated"
        self.assertNotIn("pending_interaction", (await self.http.get(path, headers=self.headers)).json())
        self.assertEqual((await self.http.post(path + "/answers", headers=headers, json=body)).status_code, 409)
        enqueue.assert_not_awaited()
        with Session(self.engine) as db, db.begin():
            db.get(AgentRun, "child-run").created_by_run_id = parent
        accepted = await self.http.post(path + "/answers", headers=headers, json=body)
        self.assertEqual(accepted.status_code, 202, accepted.text)
        enqueue.assert_awaited_once()
        with Session(self.engine) as db:
            successor = db.scalar(select(AgentRun).where(AgentRun.run_type == "resume"))
            self.assertEqual((successor.thread_id, successor.created_by_run_id), ("worker", "child-run"))
            self.assertEqual(successor.run_metadata["resume"]["answers"], body["answers"])
            self.assertEqual(db.get(AgentRun, parent).agent_status, "interrupted")

    async def test_owner_management_and_no_web_identity_for_end_users(self):
        self.assertEqual((await self.http.get(MANAGE)).status_code, 401)
        self.assertEqual((await self.http.get(MANAGE, headers=self.other)).json(), [])
        for path, body in (("/keys", {"name": "other"}), ("/users", {"external_id": "other"}), (f"/keys/{self.key}/rotate", None)):
            self.assertEqual((await self.http.post(self.url + path, json=body, headers=self.other)).status_code, 404)
        self.assertEqual((await self.http.delete(self.url + "/keys/" + self.key, headers=self.other)).status_code, 404)
        self.assertEqual((await self.http.patch(self.url, headers=self.other, json={"enabled": False})).status_code, 404)
        for data, status in ((self.data, 409), ({"agent_id": "internal"}, 422), ({"owner_uid": "two"}, 422), ({"model_spec": "unknown:model"}, 404)):
            response = await self.http.post(MANAGE, headers=self.owner, json={**self.data, **data})
            self.assertEqual(response.status_code, status)
        for value, status in (("alice", 409), (" alice", 422), ("../", 422)):
            member = await self.http.post(self.url + "/users", json={"external_id": value}, headers=self.owner)
            self.assertEqual(member.status_code, status)
        with Session(self.engine) as db:
            user = db.scalar(select(User).where(User.is_app_user))
            self.assertFalse(user.is_active)
            shadow = user.id
            self.assertNotIn("@", user.email)
            self.assertEqual(user.uid, db.scalar(select(AppEndUser.uid)))
        users = await self.http.get("/api/admin/users", headers=self.other)
        self.assertEqual(users.json()["total"], 2)
        self.assertEqual((await self.http.patch(f"/api/admin/users/{shadow}", json={"is_active": True}, headers=self.other)).status_code, 404)

    async def test_separate_credential_and_openapi_contract(self):
        paths = app.openapi()["paths"]
        self.assertEqual(paths[CALL + "/agent"]["get"]["security"], [{"AppKey": []}])
        self.assertEqual(paths[MANAGE]["get"]["security"], [{"BearerAuth": []}])
        for url in (MANAGE, "/api/auth/me", "/api/v1/agents/sessions"):
            self.assertEqual((await self.http.get(url, headers=self.headers)).status_code, 401)
        for headers in (
            self.owner, {**self.owner, **self.headers}, {**self.headers, "X-End-User-Id": "unknown"},
            {"X-App-Key": self.headers["X-App-Key"]}, {**self.headers, "X-App-Key": "am_personal_unsupported"},
            [*self.headers.items(), ("X-End-User-Id", "bob")],
        ):
            self.assertIn((await self.http.get(CALL + "/agent", headers=headers)).status_code, (401, 422))
        self.assertEqual((await self.http.get(CALL + "/agent", headers=self.headers)).json(), {"id": "public", "name": "public"})

    async def test_rotation_revocation_expiry_and_no_secret_in_list(self):
        secret = self.headers["X-App-Key"]
        self.assertTrue(secret.startswith("am_app_"))
        with Session(self.engine) as db:
            key = db.get(AppKey, self.key)
            self.assertNotIn(secret, str(vars(key)))
            expires = key.expires_at
        rotate = self.url + f"/keys/{self.key}/rotate"
        rotated = await self.http.post(rotate, headers=self.owner)
        self.assertEqual(rotated.status_code, 201)
        self.assertEqual((await self.http.post(rotate, headers=self.owner)).status_code, 404)
        self.assertEqual((await self.http.get(CALL + "/agent", headers=self.headers)).status_code, 401)
        current = {**self.headers, "X-App-Key": rotated.json()["secret"]}
        self.assertEqual((await self.http.get(CALL + "/agent", headers=current)).status_code, 200)
        overview = await self.http.get(MANAGE, headers=self.owner)
        for hidden in (secret, current["X-App-Key"], "digest", "uid"):
            self.assertNotIn(hidden, overview.text)
        self.assertEqual(sum(key["valid"] for key in overview.json()[0]["keys"]), 1)
        with Session(self.engine) as db, db.begin():
            key = db.get(AppKey, rotated.json()["id"])
            self.assertEqual(key.expires_at, expires)
            key.expires_at = datetime.now(UTC) - timedelta(minutes=1)
        self.assertEqual((await self.http.get(CALL + "/agent", headers=current)).status_code, 401)
        issued = (await self.http.post(self.url + "/keys", headers=self.owner, json={"name": "撤销"})).json()
        revoke = self.url + "/keys/" + issued["id"]
        for _ in range(2):
            self.assertEqual((await self.http.delete(revoke, headers=self.owner)).status_code, 204)
        current["X-App-Key"] = issued["secret"]
        self.assertEqual((await self.http.get(CALL + "/agent", headers=current)).status_code, 401)
        self.assertEqual((await self.http.post(revoke + "/rotate", headers=self.owner)).status_code, 404)

    async def test_disable_member_application_and_owner(self):
        for target in (self.url + "/users/1", self.url):
            for enabled in (False, True):
                self.assertEqual((await self.http.patch(target, headers=self.owner, json={"enabled": enabled})).status_code, 204)
                response = await self.http.get(CALL + "/agent", headers=self.headers)
                self.assertEqual(response.status_code, 200 if enabled else 401)
        with Session(self.engine) as db, db.begin():
            db.get(User, 1).is_active = False
        self.assertEqual((await self.http.get(CALL + "/agent", headers=self.headers)).status_code, 401)

    async def test_isolated_sessions_idempotent_input_and_projected_result(self):
        _, _, second = await self.provision("其他应用")
        await self.http.post(self.url + "/users", headers=self.owner, json={"external_id": "bob"})
        headers = {**self.headers, "Idempotency-Key": "create-1"}
        sessions = CALL + "/sessions"
        for extra in ("agent_id", "metadata", "uid", "project_id"):
            self.assertEqual((await self.http.post(sessions, headers=headers, json={extra: "denied"})).status_code, 422)
        response = await self.http.post(sessions, headers=headers, json={})
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(set(response.json()), {"session_id", "title", "agent_id"})
        session_id = response.json()["session_id"]
        self.assertEqual((await self.http.post(sessions, headers=headers, json={})).json(), response.json())
        self.assertEqual((await self.http.get(sessions, headers=self.headers)).json()["items"], [response.json()])
        inputs = sessions + "/" + session_id + "/inputs"
        headers["Idempotency-Key"] = "input-1"
        for invalid in ("  ", "a\x00b"):
            self.assertEqual((await self.http.post(inputs, headers=headers, json={"text": invalid})).status_code, 422)
        for extra in ("model_spec", "request_metadata", "uid", "agent_id"):
            self.assertEqual((await self.http.post(inputs, headers=headers, json={"text": "test", extra: "denied"})).status_code, 422)
        response = await self.http.post(inputs, headers=headers, json={"text": "test"})
        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual((await self.http.post(inputs, headers=headers, json={"text": "test"})).json(), response.json())
        self.assertEqual((await self.http.post(inputs, headers=headers, json={"text": "changed"})).status_code, 409)
        result = inputs + "/" + response.json()["input_id"]
        for outsider in (second, {**self.headers, "X-End-User-Id": "bob"}):
            self.assertEqual((await self.http.get(sessions, headers=outsider)).json()["items"], [])
            self.assertEqual((await self.http.get(result, headers=outsider)).status_code, 404)
            denied = await self.http.post(inputs, headers={**outsider, "Idempotency-Key": "other"}, json={"text": "blocked"})
            self.assertEqual(denied.status_code, 404)
        self.assertEqual((await self.http.get(result, headers=self.headers)).json()["status"], "queued")
        with Session(self.engine) as db, db.begin():
            run = db.scalars(select(AgentRun)).one()
            self.assertEqual(run.run_metadata["model_spec"], "offline:stub")
            self.assertEqual(run.uid, db.get(AppEndUser, 1).uid)
            self.assertEqual(run.uid, db.get(AgentSession, run.agent_session_id).uid)
            message = Message(agent_session_id=run.agent_session_id, agent_run_id=run.id, role="ai", content="最终回答", msg_metadata={"reasoning_content": "hidden"})
            db.add(message)
            db.flush()
            run.output_message_id, run.agent_status = message.id, "completed"
            turn = db.get(AgentTurn, run.turn_id)
            turn.result_run_id, turn.status, turn.finished_at = run.id, "completed", datetime.now(UTC)
        self.assertEqual((await self.http.get(result, headers=self.headers)).json(), {**response.json(), "status": "completed", "output": "最终回答"})
        with Session(self.engine) as db, db.begin():
            run = db.scalars(select(AgentRun)).one()
            delegated_id = str(uuid4())
            db.add(AgentRunRequest(
                request_id=delegated_id, uid=run.uid, thread_id=session_id, agent_id=run.agent_id,
                trigger_message_id=run.output_message_id, agent_request_config={"delegated_by": run.id},
                dispatch_policy="enqueue", status="queued",
            ))
        self.assertEqual((await self.http.get(inputs + "/" + delegated_id, headers=self.headers)).status_code, 404)
        by_name = {item["name"]: item for item in (await self.http.get(MANAGE, headers=self.owner)).json()}
        self.assertEqual(by_name["客服"]["input_count"], 1)
        self.assertEqual(by_name["其他应用"]["input_count"], 0)


class MigrationTest(unittest.TestCase):
    def test_existing_account_and_downgrade(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        version = migration("0066_api_apps.py")
        self.assertEqual(version.down_revision, "0061_parity_merge")
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            conn.exec_driver_sql("CREATE TABLE user (uid VARCHAR UNIQUE)")
            conn.exec_driver_sql("INSERT INTO user VALUES ('member')")
            version.upgrade()
            self.assertFalse(conn.exec_driver_sql("SELECT is_app_user FROM user").scalar_one())
            self.assertIn("api_app_user", inspect(conn).get_table_names())
            version.downgrade()
            self.assertEqual(inspect(conn).get_table_names(), ["user"])
