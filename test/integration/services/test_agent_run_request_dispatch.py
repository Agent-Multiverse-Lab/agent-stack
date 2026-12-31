"""用独立 PostgreSQL schema、Redis 队列和 MinIO 验证请求派发。"""

import asyncio
import json
import os
import unittest
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
from fastapi import FastAPI
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.api.dependencies.auth import get_current_user
from backend.api.router.controller_v1.agents import public_agents_router, subscriptions
from backend.configs import config
from backend.infrastructure.database import get_db
from backend.infrastructure.database.models import (
    Agent,
    AgentInput,
    AgentInputReceipt,
    AgentRun,
    AgentRunExecution,
    AgentSession,
    AgentSessionRelation,
    AgentTurn,
    Attachment,
    Message,
    MessageAttachment,
    ModelProvider,
    Project,
    ToolCall,
    User,
)
from backend.infrastructure.queue import agent_runs as transport
from backend.services.agent_service import attachments as attachment_service
from backend.services.agent_service.errors import AgentRunConflictError
from backend.services.agent_service.execution import request_queue as agent_run_request_queue_service
from backend.services.agent_service.execution import requests as agent_run_request_service
from backend.services.agent_service.execution import runs as run_service
from backend.services.agent_service.execution import scheduler
from backend.services.agent_service.execution.input_config import session_config
from backend.services.agent_service.repositories import AgentInputQueueRepository, AgentMessageRepository, AgentRunRepository
from backend.services.agent_service.schemas import RejectedAgentRunResponse
from backend.worker import lease
from test.support.redis_queue import RedisQueueTestCase
from test.support.schema import create_test_tables, use_postgres_sessions
from test.support.sqlite import chat_provider


@unittest.skipUnless(
    os.environ.get("RUN_REQUEST_DISPATCH_TEST") == "1",
    "通过 services 套件使用独立的 PostgreSQL、Redis 和 MinIO",
)
class AgentRunRequestDispatchTest(RedisQueueTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.schema = "test_run_request_" + uuid4().hex
        self.admin = create_async_engine(config.database_url)
        self.addAsyncCleanup(self.admin.dispose)
        async with self.admin.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{self.schema}"'))
        self.addAsyncCleanup(self.drop_schema)
        self.engine = create_async_engine(
            config.database_url,
            connect_args={"server_settings": {"search_path": self.schema}},
        )
        self.addAsyncCleanup(self.engine.dispose)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as connection:
            await connection.run_sync(
                create_test_tables, User, Agent, ModelProvider, Project, AgentSession, AgentTurn, Message, AgentRun, AgentRunExecution,
                Attachment, MessageAttachment, ToolCall, AgentSessionRelation, AgentInputReceipt, AgentInput,
            )
        self.file_id = str(uuid4())
        self.source = f"save/attachments/{self.file_id}"
        self.target = f"save/thread-1/attachments/{self.file_id}"
        async with self.sessions() as db:
            db.add(chat_provider("initial", "changed"))
            self.user = User(id=7, uid="user-1", email="request@example.test", password_hash="unused")
            db.add(self.user)
            agent = Agent(
                slug="leader", backend_id="test", name="test", internal_only=False,
                agent_config={"model_spec": "test:initial"},
            )
            db.add(agent)
            self.defaults = session_config(agent)
            db.add_all([
                AgentSession(
                    id=index, uid="user-1", thread_id=f"thread-{index}", agent_id="leader",
                    title="test", agent_session_metadata={"workspace": "demo"}, config_snapshot=self.defaults,
                )
                for index in (1, 2)
            ])
            await db.flush()
            db.add(Attachment(
                id=1, file_id=self.file_id, user_id=7, file_name="input.txt",
                content_type="text/plain", file_size=3, object_name=self.source,
            ))
            await db.commit()
        self.enterContext(use_postgres_sessions(self.sessions))

    def client(self):
        async def get_session():
            async with self.sessions() as db:
                yield db
                await db.commit()

        app = FastAPI()
        app.include_router(public_agents_router, prefix="/api")
        app.dependency_overrides[get_db] = get_session
        app.dependency_overrides[get_current_user] = lambda: self.user
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    async def test_concurrent_session_and_input_retries_through_http(self):
        async with self.engine.begin() as connection:
            # 两条样本会话指定了主键，数据库序列尚未推进。
            await connection.execute(text("SELECT setval(pg_get_serial_sequence('agent_session', 'id'), 2)"))

        base = "/api/v1/agents/sessions"
        async with self.client() as client:
            async def post_twice(url, key, payload, status):
                async def post():
                    response = await client.post(url, headers={"Idempotency-Key": key}, json=payload)
                    self.assertEqual(response.status_code, status, response.text)
                    return response.json()

                return await asyncio.gather(post(), post())

            create = {"agent_id": "leader", "config_snapshot": {"model_spec": "test:initial"}}
            first, replay = await post_twice(base, "create", create, 201)
            self.assertEqual(first["thread_id"], replay["thread_id"])
            conflict = await client.post(
                base, headers={"Idempotency-Key": "create"}, json={**create, "title": "different"},
            )
            self.assertEqual(conflict.status_code, 409, conflict.text)

            # PostgreSQL 保留时区，客户端可直接回传服务端的分页游标。
            params = {"q": "  test  ", "limit": 1}
            page = await client.get(f"{base}/search", params=params)
            self.assertEqual(page.status_code, 200, page.text)
            after = page.json()["next_cursor"]
            self.assertTrue(after)
            following = await client.get(f"{base}/search", params={**params, "after": after})
            self.assertEqual(following.status_code, 200, following.text)
            self.assertIsNone(following.json()["next_cursor"])
            self.assertEqual([r.json()["items"][0]["thread_id"] for r in (page, following)], ["thread-2", "thread-1"])

            session = f"{base}/{first['thread_id']}"
            event = {
                "type": "agent.session.input.message",
                "input": [{"role": "user", "content": [{"type": "input_text", "text": "hello"}]}],
            }
            event["options"] = {"model": "test:changed"}
            sent, repeated = await post_twice(f"{session}/events", "message", {"events": [event]}, 202)
            self.assertEqual(sent["model_spec"], "test:changed")
            await self.assert_jobs(sent["run_id"])
            receipt = await client.get(f"{session}/receipt", params={"idempotency_key": "message"})
            self.assertEqual(receipt.status_code, 200, receipt.text)
            for field in ("event_id", "input_id", "turn_id", "run_id"):
                self.assertTrue(sent[field], field)
                self.assertEqual(sent[field], repeated[field])
                self.assertEqual(sent[field], receipt.json()[field])
            for resource, key in (("inputs", "input_id"), ("runs", "run_id")):
                suffix = f"/{resource}/{sent[key]}"
                self.assertEqual((await client.get(session + suffix)).status_code, 200)
                self.assertEqual((await client.get(base + "/thread-1" + suffix)).status_code, 404)

    async def test_session_stream_resumes_then_resets_the_cursor_on_a_new_run(self):
        first, second = self.track_stream(str(uuid4())), self.track_stream(str(uuid4()))
        async with self.sessions.begin() as db:
            turn = AgentTurn(id="turn", agent_session_id=1, status="running")
            db.add(turn)
            await db.flush()
            db.add_all([
                AgentRun(id=key, uid="user-1", agent_session_id=1, thread_id="thread-1",
                         agent_id="leader", agent_status=status, turn_id=turn.id)
                for key, status in ((first, "completed"), (second, "failed"))
            ])
            await db.flush()
            turn.current_run_id = first

        # 第二段的事件 ID 小于等于第一段游标，复用偏移量会漏读它。
        failed = await transport.write_agent_run_stream_event(
            second, "agent.session.turn.failed", {"status": "failed", "error": "boom"}, "thread-1",
        )
        cursor = await transport.write_agent_run_stream_event(first, "delta", {"text": "old"}, "thread-1")
        completed = await transport.write_agent_run_stream_event(
            first, "agent.session.turn.completed", {"status": "completed"}, "thread-1",
        )
        stream = subscriptions.session_events("user-1", "thread-1", first, cursor)
        self.addAsyncCleanup(stream.aclose)
        async with asyncio.timeout(5):
            self.assertIn(f"id: {first}:{completed}\n", await anext(stream))
            async with self.sessions.begin() as db:
                await db.execute(update(AgentTurn).values(current_run_id=second))
            self.assertIn(f"id: {second}:{failed}\n", await anext(stream))
        progress = await run_service.read_subagent_progress(run_id=second)
        self.assertEqual((progress["status"], progress["terminal"], progress["error"]), ("failed", True, "boom"))
        self.assertEqual(progress["events"][0]["payload"]["run_id"], second)

    async def test_expired_stream_replays_the_saved_output_before_completion(self):
        self.addCleanup(setattr, config, "run_stream_poll_timeout_ms", config.run_stream_poll_timeout_ms)
        config.run_stream_poll_timeout_ms = 10
        run = await self.submit()
        async with self.sessions.begin() as db:
            message = Message(agent_session_id=1, agent_run_id=run.id, role="assistant",
                              content="完整答案", msg_metadata={"langgraph_message_id": "m"})
            db.add(message)
            await db.flush()
            await db.execute(update(AgentRun).where(AgentRun.id == run.id).values(
                agent_status="completed", output_message_id=message.id,
            ))
        async with asyncio.timeout(5):
            frames = [frame async for frame in run_service.stream_agent_run_events(
                run_id=run.id, current_uid="user-1", thread_id="thread-1", after_id="3-1",
            )]
        snapshot, end = [json.loads(frame.split("data: ", 1)[1]) for frame in frames]
        self.assertEqual(snapshot["type"], "agent.session.turn.output_text.snapshot")
        self.assertEqual((snapshot["message_id"], snapshot["text"]), ("m", "完整答案"))
        self.assertEqual(end["type"], "agent.session.turn.completed")
        for frame, event in zip(frames, (snapshot, end), strict=True):
            self.assertIn(f"event: {event['type']}\n", frame)
            self.assertIn("id: 3-1\n", frame)

    async def test_paused_queue_continues_and_publishes_the_input_stream(self):
        await self.add_blocking_run()
        queued = await self.submit()
        async with self.sessions.begin() as db:
            (await db.get(AgentRun, "blocker")).agent_status = "interrupted"
        async with self.sessions() as db:
            snapshot = await agent_run_request_queue_service.get_thread_queue_snapshot(
                db=db, uid=self.user.uid, thread_id="thread-1",
            )
            self.assertEqual((snapshot.queue.status, snapshot.queue.blocking_run_id), ("interrupted", "blocker"))
            self.assertIsNone(await self.promote())
            with self.assertRaisesRegex(AgentRunConflictError, "待回答的问题"):
                await agent_run_request_queue_service.steer_queued_request(
                    db=db, current_user=self.user, request_id=queued.request_id,
                )
        async with self.sessions.begin() as db:
            self.assertEqual((await AgentRunRepository(db).request_cancel("blocker")).agent_status, "cancelled")
        self.assertIsNone(await self.promote())
        async with self.sessions() as db:
            with self.assertRaisesRegex(AgentRunConflictError, "不支持转向"):
                await agent_run_request_queue_service.steer_queued_request(
                    db=db, current_user=self.user, request_id=queued.request_id,
                )

        base = "/api/v1/agents/sessions/thread-1"
        async with self.client() as client:
            queue = await client.get(f"{base}/queue")
            self.assertEqual(queue.status_code, 200, queue.text)
            self.assertTrue(queue.json()["queue"]["can_continue"])
            self.assertEqual(queue.json()["queue"]["paused_reason"], "cancelled")
            command = {"events": [{"type": "agent.session.input.continue"}]}
            headers = {"Idempotency-Key": "continue"}
            response = await client.post(f"{base}/events", headers=headers, json=command)
            self.assertEqual(response.status_code, 202, response.text)
            run_id = response.json()["run_id"]
            repeated = await client.post(f"{base}/events", headers=headers, json=command)
            self.assertEqual(repeated.json()["run_id"], run_id)
            await self.assert_jobs(run_id)
            self.assertEqual(response.json()["stream_url"], f"{base}/events?run_id={run_id}")
            self.assertEqual(response.json()["input_id"], queued.request_id)
            stream = await asyncio.wait_for(client.get(f"{base}/events?input_id={queued.request_id}"), 5)
            self.assertIn("text/event-stream", stream.headers["content-type"])
            self.assertIn("event: run_created", stream.text)
            self.assertIn(run_id, stream.text)
            conflict = await client.post(
                f"{base}/events", headers={"Idempotency-Key": "cancel"},
                json={"events": [{"type": "agent.session.input.cancel_input", "input_id": queued.request_id}]},
            )
            self.assertEqual(conflict.status_code, 409, conflict.text)
            self.assertEqual(conflict.json()["run_id"], run_id)

    async def drop_schema(self):
        async with self.admin.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{self.schema}" CASCADE'))

    async def submit(self, request_id="request-1", *, db=None, **changes):
        input_values = {
            "query": "原始输入", "agent_id": "leader", "thread_id": "thread-1",
            "request_metadata": {"type": "chat", "request_id": request_id},
            "image_content": "https://example.test/input.png",
        }
        input_values.update(changes)
        request_input = agent_run_request_service.SubmitAgentRunRequestInput(**input_values)
        current_user = self.user
        if db is not None:
            return await agent_run_request_service.submit_agent_run_request(
                db=db,
                current_user=current_user,
                request_input=request_input,
            )
        async with self.sessions() as session:
            return await agent_run_request_service.submit_agent_run_request(
                db=session,
                current_user=current_user,
                request_input=request_input,
            )

    async def counts(self):
        async with self.sessions() as db:
            return tuple([
                await db.scalar(select(func.count()).select_from(model))
                for model in (AgentInput, Message, AgentRun, MessageAttachment)
            ])

    async def add_blocking_run(self, status="running"):
        async with self.sessions() as db:
            run = await AgentRunRepository(db).create_run(
                run_id="blocker", thread_id="thread-1", agent_session_id=1,
                uid="user-1", agent_slug="leader", request_id="blocking-request",
                trigger_message_id=None, agent_status=status,
            )
            await db.commit()
            return run

    async def test_queued_job_references_committed_request_message_attachment_and_run(self):
        from test.support.object_storage import isolated_storage

        storage = self.enterContext(isolated_storage())
        bucket = attachment_service.ATTACHMENT_BUCKET_NAME
        await storage.aupload_file(bucket, self.source, b"abc", "text/plain")
        metadata = {"type": "chat", "request_id": "request-1", "attachment_file_ids": [self.file_id], "source": "web"}
        run = await self.submit(model_spec="test:changed", request_metadata=metadata)
        await self.assert_jobs(run.id)
        self.assertEqual(run.agent_status, "pending", run.error)
        self.assertIsNone(run.error_type)
        async with self.sessions() as observer:
            request = await observer.get(AgentInput, "request-1")
            message = await observer.get(Message, run.trigger_message_id)
            self.assertEqual((message.id, message.agent_run_id), (run.trigger_message_id, run.id))
            self.assertEqual((message.content, message.image_content), ("原始输入", "https://example.test/input.png"))
            self.assertEqual((message.status, message.message_type), ("completed", "multimodal"))
            self.assertEqual(message.msg_metadata, {"attachment_file_ids": [self.file_id], "source": "web"})
            self.assertEqual((request.status, request.queue_seq, request.dispatched_run_id), ("dispatched", 1, run.id))
            self.assertIsNotNone(request.dispatched_at)
            self.assertEqual(set(request.agent_request_config), {"config_snapshot"})
            snapshot = request.agent_request_config["config_snapshot"]
            self.assertEqual(snapshot["model_spec"], "test:changed")
            self.assertEqual(snapshot["tool_approval_mode"], "default")
            self.assertIsNone(snapshot["skills"])
            self.assertEqual(snapshot["preload_skills"], [])
            self.assertEqual(snapshot["summary_keep_messages"], 10)
            self.assertNotIn("uid", snapshot)
            self.assertNotIn("worker_id", snapshot)
            self.assertEqual(run.run_metadata, {**request.agent_request_config, "request_id": "request-1"})
            session = await observer.get(AgentSession, 1)
            self.assertEqual(session.config_snapshot, self.defaults)
            self.assertEqual(session.agent_session_metadata, {"workspace": "demo"})
            self.assertEqual((await observer.get(Attachment, 1)).object_name, self.target)
        self.assertEqual(await self.counts(), (1, 1, 1, 1))
        self.assertEqual(await storage.adownload_file(bucket, self.target), b"abc")
        self.assertFalse(list(storage.get_client().list_objects(bucket, prefix=self.source)))

    async def promote(self):
        return await scheduler.dispatch_next_queued_request("thread-1")

    async def finish_blocker(self):
        async with self.sessions() as db:
            await db.execute(update(AgentRun).where(AgentRun.id == "blocker").values(agent_status="completed"))
            await db.commit()

    async def test_default_enqueue_queues_without_steering_and_promotes_after_completion(self):
        await self.add_blocking_run()
        await self.submit("first")
        queued = await self.submit()
        stream = agent_run_request_queue_service.stream_request_events(
            request_id=queued.request_id, current_uid=self.user.uid, poll_interval_seconds=0.01,
        )
        self.addAsyncCleanup(stream.aclose)

        async def next_frame(kind):
            frame = await asyncio.wait_for(anext(stream), 5)
            self.assertIn(f"event: {kind}", frame)
            return json.loads(frame.split("data: ", 1)[1])

        self.assertEqual((await next_frame("queued"))["position"], 2)
        async with self.sessions() as db:
            await agent_run_request_queue_service.cancel_queued_request(db=db, current_user=self.user, request_id="first")
        self.assertEqual((await next_frame("queued"))["position"], 1)
        self.assertEqual(queued.status, "queued")
        self.assertEqual(queued.dispatch_policy, "enqueue")
        self.assertEqual(queued.queue_position, 2)
        self.assertIsNone(queued.steering_run_id)
        async with self.sessions() as db:
            self.assertFalse(await AgentInputQueueRepository(db).has_queued_steer_for_thread("thread-1"))
        self.assertIsNone(await self.promote())
        await self.finish_blocker()
        run = await self.promote()
        self.assertIsNotNone(run)
        self.assertEqual(run.request_id, "request-1")
        await self.assert_jobs(run.id)

        created = await next_frame("run_created")
        self.assertEqual(created["run_id"], run.id)
        self.assertEqual(created["stream_url"], f"/api/v1/agents/sessions/thread-1/events?run_id={run.id}")
        with self.assertRaises(StopAsyncIteration):
            await anext(stream)

    async def test_disabled_model_fails_one_input_and_dispatches_the_next(self):
        await self.add_blocking_run()
        async with self.sessions.begin() as db:
            provider = chat_provider("initial")
            provider.provider_id = "disabled"
            db.add(provider)
        await self.submit("invalid", model_spec="disabled:initial")
        await self.submit("valid", model_spec="test:initial")
        async with self.sessions.begin() as db:
            await db.execute(update(ModelProvider).where(ModelProvider.provider_id == "disabled").values(is_enabled=False))
        await self.finish_blocker()
        run = await self.promote()
        self.assertEqual(run.request_id, "valid")
        await self.assert_jobs(run.id)
        async with self.sessions() as db:
            failed = await db.get(AgentInput, "invalid")
            self.assertEqual(failed.status, "failed")
            self.assertIn("已停用", failed.error)
            self.assertIsNone(await db.scalar(select(Message).where(Message.request_id == failed.request_id)))
        frame, = [event async for event in agent_run_request_queue_service.stream_request_events(
            request_id="invalid", current_uid=self.user.uid,
        )]
        self.assertIn("event: failed", frame)
        self.assertEqual(json.loads(frame.split("data: ", 1)[1])["error"], failed.error)

    async def test_recovery_skips_paused_thread_until_old_head_is_cancelled(self):
        await self.add_blocking_run()
        await self.submit("old", dispatch_policy="steer")
        await self.submit("new")
        async with self.sessions.begin() as db:
            await AgentRunRepository(db).create_run(
                run_id="other", thread_id="thread-2", agent_session_id=2, uid=self.user.uid, agent_slug="leader",
                request_id="other-blocker", trigger_message_id=None, agent_status="running",
            )
        await self.submit("ready", thread_id="thread-2")
        async with self.sessions.begin() as db:
            failed = await db.get(AgentRun, "blocker")
            failed.agent_status, failed.finished_at = "failed", datetime.now(UTC)
            (await db.get(AgentInput, "new")).created_at = failed.finished_at + timedelta(seconds=1)
            (await db.get(AgentRun, "other")).agent_status = "completed"

        self.assertEqual(len(await scheduler.recover_ready_queued_requests()), 1)
        async with self.sessions() as db:
            other = (await db.get(AgentInput, "ready")).dispatched_run_id
            await self.assert_jobs(other)
            self.assertEqual((await db.get(AgentInput, "old")).status, "queued")
            await agent_run_request_queue_service.cancel_queued_request(db=db, current_user=self.user, request_id="old")
        async with self.sessions() as db:
            successor = (await db.get(AgentInput, "new")).dispatched_run_id
        await self.assert_jobs(other, successor)

    async def test_soft_cancel_and_steer_upgrade_contracts(self):
        user = self.user
        control = agent_run_request_queue_service
        await self.add_blocking_run()
        await self.submit("req-1", query="first", dispatch_policy="enqueue")
        second = await self.submit("req-2", query="second", dispatch_policy="enqueue")
        self.assertEqual(second.queue_position, 2)

        async with self.sessions() as db:
            with self.assertRaises(LookupError):
                await control.cancel_queued_request(db=db, current_user=User(uid="other"), request_id="req-1")
        async with self.sessions() as db:
            args = dict(db=db, current_user=user, request_id="req-2", idempotency_key="promote")
            upgraded = await control.steer_queued_request(**args)
            self.assertEqual(await control.steer_queued_request(**args), upgraded)
            self.assertEqual(upgraded.request_events_url, "/api/v1/agents/sessions/thread-1/events?input_id=req-2")
            self.assertEqual(upgraded.model_spec, "test:initial")
            self.assertEqual(upgraded.dispatch_policy, "steer")
            self.assertEqual(upgraded.queue_position, 1)
            self.assertEqual(upgraded.steering_run_id, "blocker")

        async with self.sessions() as db:
            with self.assertRaisesRegex(AgentRunConflictError, "已有等待执行的转向请求"):
                await control.steer_queued_request(db=db, current_user=user, request_id="req-1")
        async with self.sessions() as db:
            with self.assertRaisesRegex(AgentRunConflictError, "暂时不能取消"):
                await control.cancel_queued_request(db=db, current_user=user, request_id="req-2")
        async with self.sessions() as db:
            args = dict(db=db, current_user=user, request_id="req-1", idempotency_key="cancel")
            cancelled = await control.cancel_queued_request(**args)
            self.assertEqual(cancelled, {"request_id": "req-1", "status": "cancelled"})
            self.assertEqual(await control.cancel_queued_request(**args), cancelled)
            with self.assertRaisesRegex(AgentRunConflictError, "Idempotency-Key"):
                await control.cancel_queued_request(**{**args, "idempotency_key": "promote"})
        async with self.sessions() as db:
            with self.assertRaises(AgentRunConflictError):
                await control.steer_queued_request(db=db, current_user=user, request_id="req-1")
        with self.assertRaisesRegex(AgentRunConflictError, "取消"):
            await self.submit("req-1")

        await self.finish_blocker()
        promoted = await self.promote()
        self.assertIsNotNone(promoted)
        self.assertEqual(promoted.request_id, "req-2")
        await self.assert_jobs(promoted.id)

        async with self.sessions() as db:
            with self.assertRaises(AgentRunConflictError) as conflict:
                await agent_run_request_queue_service.cancel_queued_request(
                    db=db, current_user=user, request_id="req-2",
                )
            self.assertEqual(conflict.exception.run_id, promoted.id)

        async with self.sessions() as db:
            with self.assertRaises(AgentRunConflictError) as steer_conflict:
                await agent_run_request_queue_service.steer_queued_request(
                    db=db, current_user=user, request_id="req-2",
                )
            self.assertEqual(steer_conflict.exception.run_id, promoted.id)

    async def test_queued_input_keeps_accepted_context_after_session_change_and_replay(self):
        await self.add_blocking_run()
        original = {"system_prompt": "original", "mcps": ["search"], "summary_threshold": 42}
        async with self.sessions.begin() as db:
            await db.execute(update(AgentSession).values(config_snapshot={**self.defaults, **original}))
        await self.submit()
        async with self.sessions.begin() as db:
            item = await db.get(AgentInput, "request-1")
            accepted = item.agent_request_config["config_snapshot"]
            self.assertEqual(accepted["model_spec"], "test:initial")
            self.assertEqual({key: accepted[key] for key in original}, original)
            await db.execute(update(AgentSession).values(config_snapshot={**self.defaults, "system_prompt": "later", "model_spec": "test:changed"}))
        await self.submit()
        await self.finish_blocker()
        run = await self.promote()
        self.assertEqual(run.run_metadata["config_snapshot"], accepted)
        async with self.sessions() as db:
            message = await db.get(Message, run.trigger_message_id)
            self.assertNotIn("config_snapshot", message.msg_metadata or {})
        await self.assert_jobs(run.id)

    async def test_input_rejects_client_snapshots(self):
        for key in ("config_snapshot", "manifest", "manifest_fingerprint"):
            with self.assertRaisesRegex(ValueError, key):
                await self.submit(request_metadata={key: {"system_prompt": "override"}})
        self.assertEqual(await self.counts(), (0, 0, 0, 0))

    async def test_steer_retry_and_promotion_use_original_input_and_model_snapshot(self):
        await self.add_blocking_run()
        queued = await self.submit(dispatch_policy="steer")
        self.assertEqual(queued.steering_run_id, "blocker")
        retried = await self.submit(query="changed", model_spec="test:changed", dispatch_policy="steer")
        self.assertEqual(retried.status, "queued")
        self.assertEqual(retried.model_spec, "test:initial")
        async with self.sessions() as db:
            self.assertEqual(await AgentMessageRepository(db).list_messages(agent_session_id=1, limit=10), [])
            await db.execute(update(AgentSession).values(config_snapshot={**self.defaults, "model_spec": "test:changed"}))
            await db.commit()
        self.assertIsNone(await self.promote())
        await self.finish_blocker()
        first, second = await asyncio.gather(self.promote(), self.promote())
        run = first or second
        self.assertTrue(first is None or second is None)
        self.assertEqual(run.run_metadata["config_snapshot"]["model_spec"], "test:initial")
        async with self.sessions() as db:
            message = await db.get(Message, run.trigger_message_id)
            self.assertEqual((message.content, message.status, message.agent_run_id), ("原始输入", "completed", run.id))
            self.assertEqual(message.sequence, 1)
        self.assertEqual((await self.submit()).id, run.id)
        await self.assert_jobs(run.id)

    async def test_promoted_input_follows_previous_output_in_paginated_history(self):
        await self.add_blocking_run()
        await self.submit(dispatch_policy="steer")
        async with self.sessions() as db:
            output = Message(agent_session_id=1, role="assistant", agent_run_id="blocker", content="previous answer")
            db.add(output)
            await db.commit()
            output_id = output.id
        await self.finish_blocker()
        run = await self.promote()
        async with self.sessions() as db:
            repo = AgentMessageRepository(db)
            latest = await repo.list_messages(agent_session_id=1, limit=1)
            self.assertEqual(latest[0].id, run.trigger_message_id)
            older = await repo.list_messages(agent_session_id=1, limit=1, before_message_id=latest[0].id)
            self.assertEqual(older[0].id, output_id)

    async def test_single_queued_steer_constraint_enforced(self):
        await self.add_blocking_run()
        await self.submit("req-s1", dispatch_policy="steer")
        with self.assertRaisesRegex(AgentRunConflictError, "已有等待执行的转向请求"):
            await self.submit("req-s2", dispatch_policy="steer")

    async def test_approval_and_skill_options_survive_dispatch_without_entering_message_metadata(self):
        run = await self.submit(request_metadata={
            "type": "chat", "request_id": "options", "tool_approval_mode": "always_trust",
            "skills": ["demo", "demo"], "preload_skills": ["demo"],
        })
        await self.assert_jobs(run.id)
        async with self.sessions() as db:
            request = await db.get(AgentInput, "options")
            message = await db.get(Message, run.trigger_message_id)
            for key, expected in {"tool_approval_mode": "always_trust", "skills": ["demo"], "preload_skills": ["demo"]}.items():
                self.assertEqual(request.agent_request_config["config_snapshot"][key], expected)
                self.assertEqual(run.run_metadata["config_snapshot"][key], expected)
                self.assertNotIn(key, run.run_metadata)
                self.assertNotIn(key, message.msg_metadata or {})

    async def test_steer_binds_active_turn_model_and_rejects_cancelling(self):
        first = await self.submit(request_metadata={"skills": ["demo"], "tool_approval_mode": "always_trust"})
        async with self.sessions.begin() as db:
            await db.execute(update(AgentRun).values(agent_status="running"))
            await db.execute(update(AgentSession).values(config_snapshot={**self.defaults, "system_prompt": "later", "model_spec": "test:changed"}))
        with self.assertRaisesRegex(ValueError, "转向输入继承"):
            await self.submit("steer", dispatch_policy="steer", model_spec="test:changed")
        queued = await self.submit("steer", dispatch_policy="steer")
        self.assertEqual(queued.model_spec, "test:initial")
        async with self.sessions.begin() as db:
            item = await db.get(AgentInput, "steer")
            self.assertEqual(item.agent_request_config["config_snapshot"], {
                **first.run_metadata["config_snapshot"], "tool_approval_mode": "default",
            })
            await db.execute(update(AgentRun).values(agent_status="cancel_requested"))
        with self.assertRaisesRegex(AgentRunConflictError, "正在取消"):
            await self.submit("late")
        await self.assert_jobs(first.id)

    async def test_input_receipt_replays_only_the_same_intent(self):
        values = {"idempotency_key": "client-key", "request_metadata": {"type": "chat"}, "query": "original"}
        run = await self.submit(**values)
        self.assertEqual((await self.submit(**values)).id, run.id)
        for change in ({"query": "changed"}, {"model_spec": "test:changed"}, {"dispatch_policy": "steer"}):
            with self.assertRaisesRegex(AgentRunConflictError, "Idempotency-Key"):
                await self.submit(**{**values, **change})
        self.assertEqual(await self.counts(), (1, 1, 1, 0))
        await self.assert_jobs(run.id)
        async with self.sessions() as db:
            receipt = (await db.scalars(select(AgentInputReceipt))).one()
            self.assertEqual((receipt.run_id, receipt.event_type, receipt.turn_id), (run.id, "message", run.turn_id))

    async def test_consumption_failure_preserves_input_and_receipt_for_retry(self):
        from test.support.object_storage import isolated_storage

        storage = self.enterContext(isolated_storage())
        bucket = attachment_service.ATTACHMENT_BUCKET_NAME
        await storage.aupload_file(bucket, self.source, b"abc", "text/plain")
        metadata = {"type": "chat", "request_id": "request-1", "attachment_file_ids": [self.file_id]}
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "ALTER TABLE message ADD CONSTRAINT reject_first_request CHECK (request_id <> 'request-1')"
            ))
        with self.assertRaises(IntegrityError):
            await self.submit(model_spec="test:changed", request_metadata=metadata, idempotency_key="accept")
        await self.assert_jobs()
        self.assertEqual(await self.counts(), (1, 0, 0, 0))
        async with self.sessions() as db:
            self.assertEqual((await db.get(Attachment, 1)).object_name, self.target)
            self.assertEqual((await db.get(AgentInput, "request-1")).status, "queued")
            self.assertEqual(await db.scalar(select(AgentInputReceipt.input_id)), "request-1")
            self.assertEqual(await db.scalar(select(func.count()).select_from(AgentTurn)), 0)
            self.assertEqual((await db.get(AgentSession, 1)).config_snapshot, self.defaults)
        self.assertEqual(await storage.adownload_file(bucket, self.target), b"abc")
        self.assertFalse(list(storage.get_client().list_objects(bucket, prefix=self.source)))
        async with self.engine.begin() as connection:
            await connection.execute(text("ALTER TABLE message DROP CONSTRAINT reject_first_request"))
        run = await self.submit(model_spec="test:changed", request_metadata=metadata, idempotency_key="accept")
        await self.assert_jobs(run.id)
        self.assertEqual(await self.counts(), (1, 1, 1, 1))

    async def test_outage_recovery_publishes_one_job_and_allows_one_claim(self):
        async with self.unavailable_queue():
            run = await self.submit()
            self.assertEqual(run.agent_status, "pending")
            self.assertIsNone(run.error_type)
            self.assertIsNone(run.error)
            with self.assertRaises(RuntimeError):
                await lease.recover_unclaimed_pending_runs()
        await self.assert_jobs()
        await asyncio.gather(*(lease.recover_unclaimed_pending_runs() for _ in range(2)))
        self.assertEqual((await self.submit()).id, run.id)
        await self.assert_jobs(run.id)
        self.assertEqual(await self.counts(), (1, 1, 1, 0))

        async def claim(owner):
            async with self.sessions.begin() as db:
                return await AgentRunRepository(db).set_running(run.id, worker_id=owner)

        claimed = await asyncio.gather(claim("first"), claim("second"))
        self.assertEqual(sum(item is not None for item in claimed), 1)
        async with self.sessions.begin() as db:
            self.assertEqual(await AgentRunRepository(db).recover_unclaimed_pending_runs(), [])
            self.assertEqual(await db.scalar(select(func.count()).select_from(AgentRunExecution)), 1)

    async def test_lost_acknowledgement_does_not_overwrite_worker_claim(self):
        async with self.sessions() as sender:
            run = await self.submit(db=sender)
            await self.assert_jobs(run.id)
            async with self.sessions.begin() as worker:
                await AgentRunRepository(worker).set_running(run.id, worker_id="worker-1")
            async with self.unavailable_queue():
                result = await scheduler.enqueue_committed_run(sender, run)
            self.assertEqual(result.agent_status, "running")
            self.assertEqual(result.worker_id, "worker-1")
            self.assertIsNone(result.error)

    async def test_same_request_concurrently_creates_one_input_and_one_run(self):
        first, second = await asyncio.wait_for(asyncio.gather(self.submit(), self.submit()), 15)
        self.assertEqual(first.id, second.id)
        self.assertEqual(await self.counts(), (1, 1, 1, 0))
        await self.assert_jobs(first.id)

    async def test_message_can_reference_the_full_input_id(self):
        request_id = "x" * 128
        run = await self.submit(request_id)
        async with self.sessions() as db:
            self.assertEqual((await db.get(Message, run.trigger_message_id)).request_id, request_id)

    async def test_reject_during_pending_cleanup_leaves_attachment_in_staging(self):
        await self.add_blocking_run()
        async with self.sessions.begin() as db:
            await db.execute(update(AgentRun).values(
                agent_status="completed", finished_at=datetime.now(UTC), runtime_cleanup_pending=True,
            ))
        result = await self.submit(
            dispatch_policy="reject", request_metadata={"request_id": "rejected", "attachment_file_ids": [self.file_id]},
        )
        self.assertIsInstance(result, RejectedAgentRunResponse)
        self.assertEqual(await self.counts(), (1, 0, 1, 0))
        async with self.sessions() as db:
            self.assertEqual((await db.get(Attachment, 1)).object_name, self.source)
        await self.assert_jobs()

    async def test_different_requests_concurrently_accept_only_one_run(self):
        results = await asyncio.wait_for(asyncio.gather(
            self.submit("request-a", dispatch_policy="reject"),
            self.submit("request-b", dispatch_policy="reject"),
            return_exceptions=True,
        ), 15)
        self.assertEqual(sum(isinstance(value, AgentRun) for value in results), 1)
        self.assertEqual(sum(isinstance(value, RejectedAgentRunResponse) for value in results), 1)
        self.assertEqual(await self.counts(), (2, 1, 1, 0))
        await self.assert_jobs(next(item.id for item in results if isinstance(item, AgentRun)))

    async def test_same_request_across_threads_conflicts_without_duplicate_input(self):
        results = await asyncio.wait_for(asyncio.gather(
            self.submit(), self.submit(thread_id="thread-2"), return_exceptions=True,
        ), 15)
        errors = [value for value in results if isinstance(value, Exception)]
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], AgentRunConflictError)
        self.assertEqual(str(errors[0]), "request_id 已被其他请求使用")
        self.assertEqual(await self.counts(), (1, 1, 1, 0))

    async def test_existing_run_without_request_is_returned_without_writes(self):
        original = await self.add_blocking_run()
        async with self.sessions.begin() as db:
            await db.execute(update(ModelProvider).values(is_enabled=False))
        run = await self.submit("blocking-request")
        self.assertEqual(run.id, original.id)
        self.assertEqual(await self.counts(), (0, 0, 1, 0))
        await self.assert_jobs()

    async def test_request_ownership_checked_even_when_no_run_exists(self):
        await self.add_blocking_run()
        await self.submit(dispatch_policy="steer")
        with self.assertRaisesRegex(AgentRunConflictError, "其他请求"):
            await self.submit(thread_id="thread-2")
        self.assertEqual(await self.counts(), (1, 0, 1, 0))

    async def test_message_deletion_cannot_erase_queued_inputs(self):
        await self.add_blocking_run()
        await self.submit(dispatch_policy="steer")
        async with self.sessions.begin() as db:
            await db.execute(delete(Message))
        self.assertEqual(await self.counts(), (1, 0, 1, 0))
        async with self.sessions.begin() as db:
            await db.execute(delete(AgentSession).where(AgentSession.id == 1))
        self.assertEqual(await self.counts(), (0, 0, 0, 0))

    async def test_attachment_only_input_binds_links_on_dispatch_in_original_order(self):
        await self.add_blocking_run()
        other_file_id = str(uuid4())
        async with self.sessions.begin() as db:
            (await db.get(Attachment, 1)).object_name = self.target
            db.add(Attachment(
                id=2, file_id=other_file_id, user_id=7, file_name="other.txt",
                content_type="text/plain", file_size=3, object_name="save/thread-1/attachments/other",
            ))
        await self.submit(query="", image_content=None, request_metadata={
            "request_id": "files", "attachment_file_ids": [other_file_id, self.file_id, other_file_id],
        })
        self.assertEqual(await self.counts(), (1, 0, 1, 0))
        await self.finish_blocker()
        run = await self.promote()
        self.assertEqual(await self.counts(), (1, 1, 2, 2))
        async with self.sessions() as db:
            message = await db.get(Message, run.trigger_message_id)
            self.assertEqual((message.message_type, message.content, message.agent_run_id), ("attachment", "", run.id))
            self.assertEqual(message.msg_metadata["attachment_file_ids"], [other_file_id, self.file_id])
            ids = await db.scalars(select(MessageAttachment.attachment_id).where(
                MessageAttachment.message_id == message.id,
            ).order_by(MessageAttachment.position))
            self.assertEqual(ids.all(), [2, 1])

    async def test_deleted_queued_attachment_fails_only_its_input(self):
        await self.add_blocking_run()
        async with self.sessions.begin() as db:
            (await db.get(Attachment, 1)).object_name = self.target
        await self.submit(request_metadata={"request_id": "bad-file", "attachment_file_ids": [self.file_id]})
        await self.submit("later")
        async with self.sessions.begin() as db:
            (await db.get(Attachment, 1)).deleted_at = datetime.now(UTC)
        await self.finish_blocker()
        run = await self.promote()
        self.assertEqual(run.request_id, "later")
        self.assertEqual(await self.counts(), (2, 1, 2, 0))
        async with self.sessions() as db:
            self.assertEqual((await db.get(AgentInput, "bad-file")).status, "failed")
            self.assertEqual(await db.scalar(select(Message.request_id)), "later")

    async def test_agent_session_delete_cascades_to_request(self):
        await self.submit()
        async with self.sessions() as db:
            await db.execute(delete(AgentSession).where(AgentSession.id == 1))
            await db.commit()
        self.assertEqual(await self.counts(), (0, 0, 0, 0))
