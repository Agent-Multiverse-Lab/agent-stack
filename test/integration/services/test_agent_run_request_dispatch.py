"""请求持久化与派发的 SQLite 验证及独立 PostgreSQL schema 集成测试。"""

import asyncio
import importlib.util
import os
import unittest
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from sqlalchemy import create_engine, delete, func, inspect, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from backend.api.dependencies.auth import get_current_user
from backend.api.router.public_v1.agents import public_agents_router
from backend.configs import config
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
    Attachment,
    Message,
    MessageAttachment,
    Project,
    ToolCall,
    User,
)
from backend.services.agent_service import attachments as attachment_service
from backend.services.agent_service.errors import AgentRunConflictError
from backend.services.agent_service.execution import request_queue as agent_run_request_queue_service
from backend.services.agent_service.execution import requests as agent_run_request_service
from backend.services.agent_service.execution import scheduler
from backend.services.agent_service.repositories import AgentMessageRepository, AgentRunRepository, AgentRunRequestQueueRepository, AgentRunRequestRepository, AgentSessionRepository
from backend.services.agent_service.schemas import RejectedAgentRunResponse
from test import PROJECT_ROOT
from test.support.schema import create_test_tables

MIGRATION_PATH = PROJECT_ROOT / "migrate/versions/0028_agent_run_request.py"
spec = importlib.util.spec_from_file_location("run_request_migration", MIGRATION_PATH)
migration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migration)

queue_spec = importlib.util.spec_from_file_location("queue_migration", MIGRATION_PATH.with_name("0031_request_dispatch_queue.py"))
queue_migration = importlib.util.module_from_spec(queue_spec)
queue_spec.loader.exec_module(queue_migration)

model_config_spec = importlib.util.spec_from_file_location(
    "model_config_migration", MIGRATION_PATH.with_name("0036_request_model_spec.py")
)
model_config_migration = importlib.util.module_from_spec(model_config_spec)
model_config_spec.loader.exec_module(model_config_migration)

lifecycle_spec = importlib.util.spec_from_file_location(
    "lifecycle_migration", MIGRATION_PATH.with_name("0037_request_dispatch_lifecycle.py")
)
lifecycle_migration = importlib.util.module_from_spec(lifecycle_spec)
lifecycle_spec.loader.exec_module(lifecycle_migration)

session_spec = importlib.util.spec_from_file_location(
    "agent_session_migration", MIGRATION_PATH.with_name("0039_agent_session.py")
)
session_migration = importlib.util.module_from_spec(session_spec)
session_spec.loader.exec_module(session_migration)
turn_migration = import_module("migrate.versions.0040_agent_turn")
drop_turn_parent = import_module("migrate.versions.0041_drop_turn_parent")


class AgentRunRequestRepositoryTest(unittest.IsolatedAsyncioTestCase):
    """用 SQLite 验证实际 SQL 与迁移；PostgreSQL 行锁竞争由下方集成测试验证。"""

    def setUp(self):
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        with self.engine.begin() as connection:
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            create_test_tables(connection, Project, AgentSession, AgentTurn, Message, ToolCall, AgentRun, AgentRunRequest)
        self.db = Session(self.engine, expire_on_commit=False)
        self.addCleanup(self.db.close)
        self.db.add(AgentSession(
            id=1, uid="user-1", thread_id="thread-1", agent_id="leader", title="test",
            agent_session_metadata={"model_spec": "test:initial"},
        ))
        self.db.flush()
        self.db.add(Message(
            id=1, agent_session_id=1, role="user", content="original",
            image_content="image", msg_metadata={"source": "test"},
        ))
        self.db.commit()
        db = self.db

        class AsyncSessionAdapter:
            def add(self, value):
                db.add(value)

            async def execute(self, statement):
                return db.execute(statement)

            async def flush(self):
                db.flush()

        self.session = AsyncSessionAdapter()
        self.repository = AgentRunRequestRepository(self.session)
        self.queue = AgentRunRequestQueueRepository(self.session)

    @staticmethod
    def migrate(connection, action):
        with patch.object(migration, "op", Operations(MigrationContext.configure(connection))):
            getattr(migration, action)()

    async def create_request(self):
        return await self.repository.create_agent_run_request(
            request_id="request-1", uid="user-1", thread_id="thread-1",
            agent_id="leader", trigger_message_id=1, dispatch_policy="reject", status="dispatched",
            agent_request_config={"model_spec": "test:initial"},
        )

    async def test_reads_request_and_current_agent_session_configuration(self):
        await self.create_request()
        self.db.commit()
        self.db.execute(update(AgentSession).values(agent_session_metadata={"model_spec": "test:changed"}))
        self.db.commit()
        request = await self.repository.get_run_request_by_request_id("request-1")
        agent_session = await AgentSessionRepository(self.session).get_agent_session_by_thread_id_for_user(
            thread_id=request.thread_id, user_id=request.uid, for_update=True,
        )
        self.assertEqual(agent_session.agent_session_metadata, {"model_spec": "test:changed"})
        self.assertEqual(request.agent_request_config, {"model_spec": "test:initial"})
        self.assertEqual(request.trigger_message_id, 1)
        message = self.db.get(Message, request.trigger_message_id)
        self.assertEqual((message.content, message.image_content, message.msg_metadata), (
            "original", "image", {"source": "test"},
        ))
        self.assertEqual(set(AgentRunRequest.__table__.columns.keys()), {
            "request_id", "uid", "thread_id", "agent_id", "trigger_message_id", "created_at",
            "dispatch_policy", "status", "queue_seq", "agent_request_config",
            "dispatched_run_id", "dispatched_at", "error", "updated_at",
        })

    async def test_run_rollback_preserves_request_and_leaves_message_unbound(self):
        await self.create_request()
        self.db.commit()
        run = await AgentRunRepository(self.session).create_run(
            run_id="run-1", uid="user-1", agent_session_id=1, thread_id="thread-1",
            agent_slug="leader", request_id="request-1", trigger_message_id=1,
        )
        await AgentMessageRepository(self.session).bind_input_message_to_run(run)
        self.db.rollback()
        self.assertIsNotNone(await self.repository.get_run_request_by_request_id("request-1"))
        self.assertIsNone(self.db.get(Message, 1).agent_run_id)
        self.assertIsNone(self.db.get(AgentRun, "run-1"))

    async def test_repository_does_not_commit_and_message_delete_cascades(self):
        await self.create_request()
        self.db.rollback()
        self.assertIsNone(await self.repository.get_run_request_by_request_id("request-1"))
        await self.create_request()
        self.db.commit()
        self.db.execute(delete(Message))
        self.db.commit()
        self.assertIsNone(await self.repository.get_run_request_by_request_id("request-1"))

    async def test_enqueue_does_not_trigger_steer_and_pops_in_fifo_order(self):
        from datetime import UTC, datetime, timedelta

        await AgentRunRepository(self.session).create_run(
            run_id="run-active", uid="user-1", agent_session_id=1, thread_id="thread-1",
            agent_slug="leader", request_id="blocking-request", trigger_message_id=None,
            agent_status="running",
        )
        await self.repository.create_agent_run_request(
            request_id="request-enqueue", uid="user-1", thread_id="thread-1",
            agent_id="leader", trigger_message_id=1, dispatch_policy="enqueue",
            status="queued", queue_seq=await self.queue.get_next_queue_seq("thread-1"),
            agent_request_config={"model_spec": "test:initial"},
        )
        self.db.execute(
            update(AgentRunRequest)
            .where(AgentRunRequest.request_id == "request-enqueue")
            .values(created_at=datetime.now(UTC) - timedelta(seconds=121))
        )
        self.db.commit()

        self.assertFalse(await self.queue.has_queued_steer_for_thread("thread-1"))

        await self.repository.create_agent_run_request(
            request_id="request-steer", uid="user-1", thread_id="thread-1",
            agent_id="leader", trigger_message_id=1, dispatch_policy="steer",
            status="queued", queue_seq=await self.queue.get_next_queue_seq("thread-1"),
            agent_request_config={"model_spec": "test:initial"},
        )
        self.db.commit()
        self.assertTrue(await self.queue.has_queued_steer_for_thread("thread-1"))

        listed = await self.queue.list_queued_for_thread("thread-1", uid="user-1")
        self.assertEqual([item.request_id for item in listed], ["request-steer", "request-enqueue"])
        self.assertEqual(listed[0].trigger_message.content, "original")

        first = await self.queue.pop_next_queued_for_thread("thread-1")
        self.assertEqual(first.request_id, "request-steer")
        await self.queue.mark_dispatched(first.request_id)
        second = await self.queue.pop_next_queued_for_thread("thread-1")
        self.assertEqual(second.request_id, "request-enqueue")
        await self.queue.mark_dispatched(second.request_id)
        self.assertIsNone(await self.queue.pop_next_queued_for_thread("thread-1"))
        self.db.commit()

    async def test_upgrade_cancel_and_list_messages_filter(self):
        msg_cancelled = Message(
            agent_session_id=1, role="user", content="drop me", status="queued",
        )
        self.db.add(msg_cancelled)
        self.db.flush()
        msg_steer = Message(
            agent_session_id=1, role="user", content="steer me", status="queued",
        )
        self.db.add(msg_steer)
        self.db.flush()

        await self.repository.create_agent_run_request(
            request_id="req-cancel", uid="user-1", thread_id="thread-1",
            agent_id="leader", trigger_message_id=msg_cancelled.id,
            dispatch_policy="enqueue", status="queued", queue_seq=1,
            agent_request_config={"model_spec": "test:initial"},
        )
        await self.repository.create_agent_run_request(
            request_id="req-upgrade", uid="user-1", thread_id="thread-1",
            agent_id="leader", trigger_message_id=msg_steer.id,
            dispatch_policy="enqueue", status="queued", queue_seq=2,
            agent_request_config={"model_spec": "test:initial"},
        )
        self.db.commit()

        upgraded = await self.queue.upgrade_queued_to_steer("req-upgrade", uid="user-1")
        self.assertIsNotNone(upgraded)
        self.assertEqual(upgraded.dispatch_policy, "steer")
        self.assertIsNone(await self.queue.upgrade_queued_to_steer("req-upgrade", uid="other"))

        cancelled = await self.queue.cancel_queued_request("req-cancel", uid="user-1")
        self.assertIsNotNone(cancelled)
        self.assertEqual(cancelled.status, "cancelled")
        self.db.commit()
        self.db.expire_all()

        self.assertEqual(self.db.get(Message, msg_cancelled.id).status, "cancelled")
        listed = await self.queue.list_queued_for_thread("thread-1", uid="user-1")
        self.assertEqual([item.request_id for item in listed], ["req-upgrade"])

        agent_sessions = AgentMessageRepository(self.session)
        visible = await agent_sessions.list_messages(agent_session_id=1, limit=10)
        self.assertEqual([item.id for item in visible], [1])



@unittest.skipUnless(
    os.environ.get("RUN_REQUEST_DISPATCH_TEST") == "1",
    "设置 RUN_REQUEST_DISPATCH_TEST=1 执行 PostgreSQL 请求派发测试",
)
class AgentRunRequestDispatchTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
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
                create_test_tables, User, Agent, Project, AgentSession, AgentTurn, Message, AgentRun, AgentRunExecution,
                Attachment, MessageAttachment, ToolCall, AgentSessionRelation, AgentInputReceipt,
            )
            # 历史迁移按对应版本的表名执行。
            await connection.run_sync(self.migrate_session_and_turn, "downgrade")
            await connection.run_sync(self.migrate, "upgrade")
            await connection.run_sync(self.migrate_queue, "upgrade")
            await connection.run_sync(self.migrate_model_config, "upgrade")
            await connection.run_sync(self.migrate_lifecycle, "upgrade")
            await connection.run_sync(self.migrate_session_and_turn, "upgrade")
        self.file_id = str(uuid4())
        self.source = f"save/attachments/{self.file_id}"
        self.target = f"save/thread-1/attachments/{self.file_id}"
        async with self.sessions() as db:
            db.add(User(id=7, uid="user-1", email="request@example.test", password_hash="unused"))
            db.add(Agent(
                slug="leader", backend_id="test", name="test", internal_only=False,
                agent_config={"model_spec": "test:initial"},
            ))
            db.add_all([
                AgentSession(
                    id=index, uid="user-1", thread_id=f"thread-{index}", agent_id="leader",
                    title="test", agent_session_metadata={"model_spec": "test:initial", "workspace": "demo"},
                )
                for index in (1, 2)
            ])
            await db.flush()
            db.add(Attachment(
                id=1, file_id=self.file_id, user_id=7, file_name="input.txt",
                content_type="text/plain", file_size=3, object_name=self.source,
            ))
            await db.commit()
        self.enqueue = AsyncMock()
        self.model = AsyncMock(
            side_effect=lambda _db, model_ref, *, category="chat": SimpleNamespace(
                model_ref=model_ref, category=category
            )
        )
        self.storage = SimpleNamespace(acopy_file=AsyncMock(), adelete_file=AsyncMock())
        for current in (
            patch.object(agent_run_request_service, "enqueue_agent_run", self.enqueue),
            patch.object(scheduler, "enqueue_agent_run", self.enqueue),
            patch.object(agent_run_request_service, "get_enabled_model", self.model),
            patch.object(scheduler, "get_enabled_model", self.model),
            patch.object(attachment_service, "get_storage", return_value=self.storage),
            patch.object(scheduler.logger, "exception"),
        ):
            current.start()
            self.addCleanup(current.stop)

    async def test_concurrent_session_and_input_retries_through_http(self):
        async with self.engine.begin() as connection:
            # 两条样本会话指定了主键，数据库序列尚未推进。
            await connection.execute(text("SELECT setval(pg_get_serial_sequence('agent_session', 'id'), 2)"))

        async def get_session():
            async with self.sessions() as db:
                yield db
                await db.commit()

        app = FastAPI()
        app.include_router(public_agents_router, prefix="/api")
        app.dependency_overrides[get_db] = get_session
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(uid="user-1", id=7)
        base = "/api/v1/agents/sessions"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            async def post_twice(url, key, payload, status):
                async def post():
                    response = await client.post(url, headers={"Idempotency-Key": key}, json=payload)
                    self.assertEqual(response.status_code, status, response.text)
                    return response.json()

                return await asyncio.gather(post(), post())

            with patch("backend.services.agent_service.sessions.management.get_enabled_model", self.model):
                create = {"agent_id": "leader", "metadata": {"model_spec": "test:initial"}}
                first, replay = await post_twice(base, "create", create, 201)
                self.assertEqual(first["thread_id"], replay["thread_id"])
                conflict = await client.post(
                    base, headers={"Idempotency-Key": "create"}, json={**create, "title": "different"},
                )
                self.assertEqual(conflict.status_code, 409, conflict.text)

            session = f"{base}/{first['thread_id']}"
            event = {
                "type": "agent.session.input.message",
                "input": [{"role": "user", "content": [{"type": "input_text", "text": "hello"}]}],
            }
            with patch("backend.api.router.public_v1.agents.events.config", enable_run_queue=True):
                sent, repeated = await post_twice(f"{session}/events", "message", {"events": [event]}, 202)
            self.enqueue.assert_awaited_once()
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

    async def drop_schema(self):
        async with self.admin.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{self.schema}" CASCADE'))

    @staticmethod
    def migrate(connection, action):
        with patch.object(migration, "op", Operations(MigrationContext.configure(connection))):
            getattr(migration, action)()

    @staticmethod
    def migrate_queue(connection, action):
        with patch.object(queue_migration, "op", Operations(MigrationContext.configure(connection))):
            getattr(queue_migration, action)()

    @staticmethod
    def migrate_model_config(connection, action):
        with patch.object(model_config_migration, "op", Operations(MigrationContext.configure(connection))):
            getattr(model_config_migration, action)()

    @staticmethod
    def migrate_lifecycle(connection, action):
        with patch.object(lifecycle_migration, "op", Operations(MigrationContext.configure(connection))):
            getattr(lifecycle_migration, action)()

    @staticmethod
    def migrate_session_and_turn(connection, action):
        revisions = (
            session_migration, turn_migration, drop_turn_parent, import_module("migrate.versions.0043_peer_agents"),
            import_module("migrate.versions.0046_turn_lifecycle"),
            import_module("migrate.versions.0047_agent_input_receipt"),
            import_module("migrate.versions.0048_cooperation_sessions"),
        )
        for revision in reversed(revisions) if action == "downgrade" else revisions:
            with patch.object(revision, "op", Operations(MigrationContext.configure(connection))):
                getattr(revision, action)()

    async def submit(self, request_id="request-1", *, db=None, **changes):
        input_values = {
            "query": "原始输入", "agent_id": "leader", "thread_id": "thread-1",
            "request_metadata": {"type": "chat", "request_id": request_id},
            "image_content": "https://example.test/input.png",
        }
        input_values.update(changes)
        request_input = agent_run_request_service.SubmitAgentRunRequestInput(**input_values)
        current_user = SimpleNamespace(id=7, uid="user-1")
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
                for model in (AgentRunRequest, Message, AgentRun, MessageAttachment)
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

    async def test_enqueue_sees_committed_request_message_attachment_and_run(self):
        snapshots = []

        async def enqueue(run_id):
            async with self.sessions() as observer:
                request = await observer.get(AgentRunRequest, "request-1")
                run = await observer.get(AgentRun, run_id)
                message = await observer.get(Message, request.trigger_message_id)
                snapshots.append((
                    message.id, run.trigger_message_id, message.agent_run_id,
                    message.content, message.image_content, message.msg_metadata["attachment_file_ids"],
                    run.run_metadata, await observer.scalar(select(func.count()).select_from(MessageAttachment)),
                ))

        self.enqueue.side_effect = enqueue
        run = await self.submit(request_metadata={
            "type": "chat", "request_id": "request-1", "attachment_file_ids": [self.file_id],
        })
        # 投递异常会被业务代码转成 Run 失败，在回调之外核对独立事务的快照。
        self.enqueue.assert_awaited_once_with(run.id)
        self.assertEqual(run.agent_status, "pending", run.error)
        self.assertIsNone(run.error_type)
        self.assertIsNotNone(run.trigger_message_id)
        self.assertEqual(snapshots, [(
            run.trigger_message_id, run.trigger_message_id, run.id,
            "原始输入", "https://example.test/input.png", [self.file_id],
            {"model_spec": "test:initial", "request_id": "request-1"}, 1,
        )])
        self.assertEqual(await self.counts(), (1, 1, 1, 1))
        self.storage.adelete_file.assert_awaited_once_with(attachment_service.ATTACHMENT_BUCKET_NAME, self.source)

    async def test_busy_reject_persists_rejected_and_skips_enqueue(self):
        await self.add_blocking_run()
        rejected = await self.submit(dispatch_policy="reject")
        self.assertIsInstance(rejected, RejectedAgentRunResponse)
        self.assertEqual(rejected.status, "rejected")
        self.assertEqual(await self.counts(), (1, 1, 1, 0))
        self.enqueue.assert_not_awaited()

    async def promote(self):
        from contextlib import asynccontextmanager
        @asynccontextmanager
        async def session_context():
            async with self.sessions() as db:
                yield db
        with patch.object(scheduler, "session_context", session_context):
            return await scheduler.dispatch_next_queued_request("thread-1")

    async def finish_blocker(self):
        async with self.sessions() as db:
            await db.execute(update(AgentRun).where(AgentRun.id == "blocker").values(agent_status="completed"))
            await db.commit()

    async def test_default_enqueue_queues_without_steering_and_promotes_after_completion(self):
        await self.add_blocking_run()
        queued = await self.submit()
        self.assertEqual(queued.status, "queued")
        self.assertEqual(queued.dispatch_policy, "enqueue")
        self.assertEqual(queued.queue_position, 1)
        self.assertIsNone(queued.steering_run_id)
        async with self.sessions() as db:
            self.assertFalse(await AgentRunRequestQueueRepository(db).has_queued_steer_for_thread("thread-1"))
        self.assertIsNone(await self.promote())
        await self.finish_blocker()
        run = await self.promote()
        self.assertIsNotNone(run)
        self.assertEqual(run.request_id, "request-1")
        self.enqueue.assert_awaited_once()

    async def test_soft_cancel_and_steer_upgrade_contracts(self):
        user = SimpleNamespace(id=7, uid="user-1")
        await self.add_blocking_run()
        await self.submit("req-1", query="first", dispatch_policy="enqueue")
        second = await self.submit("req-2", query="second", dispatch_policy="enqueue")
        self.assertEqual(second.queue_position, 2)

        async with self.sessions() as db:
            upgraded = await agent_run_request_queue_service.steer_queued_request(
                db=db, current_user=user, request_id="req-2",
            )
            self.assertEqual(upgraded.dispatch_policy, "steer")
            self.assertEqual(upgraded.queue_position, 1)
            self.assertEqual(upgraded.steering_run_id, "blocker")

        async with self.sessions() as db:
            cancelled = await agent_run_request_queue_service.cancel_queued_request(
                db=db, current_user=user, request_id="req-1",
            )
            self.assertEqual(cancelled, {"request_id": "req-1", "status": "cancelled"})
            again = await agent_run_request_queue_service.cancel_queued_request(
                db=db, current_user=user, request_id="req-1",
            )
            self.assertEqual(again["status"], "cancelled")

        with self.assertRaisesRegex(AgentRunConflictError, "取消"):
            await self.submit("req-1")

        await self.finish_blocker()
        promoted = await self.promote()
        self.assertIsNotNone(promoted)
        self.assertEqual(promoted.request_id, "req-2")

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

    async def test_steer_retry_and_promotion_use_original_input_and_model_snapshot(self):
        await self.add_blocking_run()
        queued = await self.submit(dispatch_policy="steer")
        self.assertEqual(queued.steering_run_id, "blocker")
        retried = await self.submit(query="changed", model_spec="test:changed", dispatch_policy="steer")
        self.assertEqual(retried.status, "queued")
        self.assertEqual(retried.model_spec, "test:initial")
        async with self.sessions() as db:
            self.assertEqual(await AgentMessageRepository(db).list_messages(agent_session_id=1, limit=10), [])
            await db.execute(update(AgentSession).values(agent_session_metadata={"model_spec": "test:changed"}))
            await db.commit()
        self.assertIsNone(await self.promote())
        await self.finish_blocker()
        first, second = await asyncio.gather(self.promote(), self.promote())
        run = first or second
        self.assertTrue(first is None or second is None)
        self.assertEqual(run.run_metadata["model_spec"], "test:initial")
        async with self.sessions() as db:
            message = await db.get(Message, run.trigger_message_id)
            self.assertEqual((message.content, message.status, message.agent_run_id), ("原始输入", "completed", run.id))
            self.assertGreater(message.sequence, 1)
        self.assertEqual((await self.submit()).id, run.id)
        self.enqueue.assert_awaited_once()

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

    async def test_pending_interaction_rejects_without_input(self):
        await self.add_blocking_run("interrupted")
        for policy in ("enqueue", "reject", "steer"):
            with self.assertRaisesRegex(AgentRunConflictError, "待回答"):
                await self.submit(dispatch_policy=policy)
        self.assertEqual(await self.counts(), (0, 0, 1, 0))
        self.enqueue.assert_not_awaited()

    async def test_reception_failure_rolls_back_input_links_and_copied_target(self):
        with patch.object(AgentRunRequestRepository, "create_agent_run_request", AsyncMock(side_effect=RuntimeError("receive failed"))):
            with self.assertRaisesRegex(RuntimeError, "receive failed"):
                await self.submit(request_metadata={"type": "chat", "request_id": "request-1", "attachment_file_ids": [self.file_id]})
        self.assertEqual(await self.counts(), (0, 0, 0, 0))
        self.storage.adelete_file.assert_awaited_once_with(attachment_service.ATTACHMENT_BUCKET_NAME, self.target)
        async with self.sessions() as db:
            self.assertEqual((await db.get(Attachment, 1)).object_name, self.source)
        self.enqueue.assert_not_awaited()

    async def test_run_creation_failure_rolls_back_received_input(self):
        with patch.object(AgentRunRepository, "create_run", AsyncMock(side_effect=RuntimeError("create failed"))):
            with self.assertRaisesRegex(RuntimeError, "create failed"):
                await self.submit()
        self.assertEqual(await self.counts(), (0, 0, 0, 0))
        await self.submit()
        self.assertEqual(await self.counts(), (1, 1, 1, 0))

    async def test_enqueue_outage_republishes_same_pending_run_once_claimed(self):
        self.enqueue.side_effect = RuntimeError("redis unavailable")
        run = await self.submit()
        self.assertEqual(run.agent_status, "pending")
        self.assertIsNone(run.error_type)
        self.assertIsNone(run.error)
        self.assertEqual(await self.counts(), (1, 1, 1, 0))
        self.assertEqual((await self.submit()).id, run.id)
        self.enqueue.assert_awaited_once()

        # 模拟提交成功后 Redis 短暂不可达。重启后多个调度器可能补发，但只允许一次认领。
        async with self.sessions.begin() as db:
            pending = await AgentRunRepository(db).recover_unclaimed_pending_runs()
            self.assertEqual([item.id for item in pending], [run.id])

        async def claim(owner):
            async with self.sessions.begin() as db:
                return await AgentRunRepository(db).set_running(run.id, worker_id=owner)

        claimed = await asyncio.gather(claim("first"), claim("second"))
        self.assertEqual(sum(item is not None for item in claimed), 1)
        async with self.sessions.begin() as db:
            self.assertEqual(await AgentRunRepository(db).recover_unclaimed_pending_runs(), [])
            self.assertEqual(await db.scalar(select(func.count()).select_from(AgentRunExecution)), 1)

    @unittest.skipUnless(os.getenv("SANDBOX_TEST_REDIS_URL"), "需要独立 Redis")
    async def test_outage_before_publish_recovers_one_arq_job_from_postgres(self):
        from arq.connections import ArqRedis
        from arq.constants import job_key_prefix

        from backend.infrastructure.queue import agent_runs as transport
        from backend.infrastructure.storage import create_arq_pool
        from backend.worker import lease

        self.assertEqual(config.redis_url, os.environ["SANDBOX_TEST_REDIS_URL"])
        queue = f"dispatch-recovery:{uuid4()}"
        self.enterContext(patch.object(config, "arq_queue_name", queue))
        self.enterContext(patch.object(lease.postgres_manager, "get_async_session_context", self.sessions.begin))
        offline = ArqRedis(unix_socket_path=f"/tmp/missing-redis-{uuid4()}.sock")
        self.addAsyncCleanup(offline.aclose)
        self.enqueue.side_effect = transport.enqueue_agent_run
        with patch.object(transport, "_arq_pool", offline):
            run = await self.submit()
            self.assertEqual(run.agent_status, "pending")
            with self.assertRaises(RuntimeError):
                await lease.recover_unclaimed_pending_runs()

        pool = await create_arq_pool()
        job_id = f"run:{run.id}"

        async def delete_job():
            await pool.delete(queue, job_key_prefix + job_id)

        self.addAsyncCleanup(pool.aclose)
        self.addAsyncCleanup(delete_job)
        with patch.object(transport, "_arq_pool", pool):
            await asyncio.gather(*(lease.recover_unclaimed_pending_runs() for _ in range(2)))
            self.assertEqual(await pool.zrange(queue, 0, -1), [job_id.encode()])
            self.assertEqual((await self.submit()).id, run.id)
            self.assertEqual(await self.counts(), (1, 1, 1, 0))

    async def test_enqueue_error_after_worker_claim_does_not_overwrite_running(self):
        async def enqueue(run_id):
            async with self.sessions() as worker:
                await AgentRunRepository(worker).set_running(run_id, worker_id="worker-1")
                await worker.commit()
            raise RuntimeError("response lost")
        self.enqueue.side_effect = enqueue
        run = await self.submit()
        self.assertEqual(run.agent_status, "running")
        self.assertEqual(run.worker_id, "worker-1")
        self.assertIsNone(run.error)

    async def test_same_request_concurrently_creates_one_input_and_one_run(self):
        first, second = await asyncio.wait_for(asyncio.gather(self.submit(), self.submit()), 15)
        self.assertEqual(first.id, second.id)
        self.assertEqual(await self.counts(), (1, 1, 1, 0))
        self.enqueue.assert_awaited_once()

    async def test_different_requests_concurrently_accept_only_one_run(self):
        results = await asyncio.wait_for(asyncio.gather(
            self.submit("request-a", dispatch_policy="reject"),
            self.submit("request-b", dispatch_policy="reject"),
            return_exceptions=True,
        ), 15)
        self.assertEqual(sum(isinstance(value, AgentRun) for value in results), 1)
        self.assertEqual(sum(isinstance(value, RejectedAgentRunResponse) for value in results), 1)
        self.assertEqual(await self.counts(), (2, 2, 1, 0))
        self.enqueue.assert_awaited_once()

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
        self.model.side_effect = ValueError("model disabled")
        run = await self.submit("blocking-request")
        self.assertEqual(run.id, original.id)
        self.assertEqual(await self.counts(), (0, 0, 1, 0))
        self.enqueue.assert_not_awaited()

    async def test_request_ownership_checked_even_when_no_run_exists(self):
        await self.add_blocking_run()
        await self.submit(dispatch_policy="steer")
        with self.assertRaisesRegex(AgentRunConflictError, "其他请求"):
            await self.submit(thread_id="thread-2")
        self.assertEqual(await self.counts(), (1, 1, 1, 0))

    async def test_migration_roundtrip_preserves_runs_and_request_config_schema(self):
        run = await self.submit()
        async with self.engine.begin() as connection:
            columns = await connection.run_sync(lambda db: inspect(db).get_columns("agent_run_request"))
            self.assertEqual({column["name"] for column in columns}, {
                "request_id", "uid", "thread_id", "agent_id", "trigger_message_id", "created_at",
                "dispatch_policy", "status", "queue_seq", "agent_request_config",
                "dispatched_run_id", "dispatched_at", "error", "updated_at",
            })
            await connection.run_sync(self.migrate_session_and_turn, "downgrade")
            await connection.run_sync(self.migrate_lifecycle, "downgrade")
            await connection.run_sync(self.migrate_lifecycle, "upgrade")
            self.assertEqual(await connection.scalar(select(AgentRunRequest.request_id)), "request-1")
            await connection.run_sync(self.migrate_lifecycle, "downgrade")
            await connection.run_sync(self.migrate_model_config, "downgrade")
            await connection.run_sync(self.migrate_queue, "downgrade")
            await connection.run_sync(self.migrate, "downgrade")
            self.assertEqual(await connection.scalar(select(AgentRun.id)), run.id)
            await connection.run_sync(self.migrate, "upgrade")
            await connection.run_sync(self.migrate_queue, "upgrade")
            await connection.run_sync(self.migrate_model_config, "upgrade")
            await connection.run_sync(self.migrate_lifecycle, "upgrade")
            await connection.run_sync(self.migrate_session_and_turn, "upgrade")
            self.assertEqual(await connection.scalar(select(func.count()).select_from(AgentRunRequest)), 0)
        self.assertEqual((await self.submit()).id, run.id)

    async def test_message_delete_cascades_to_request(self):
        await self.add_blocking_run()
        await self.submit(dispatch_policy="steer")
        async with self.sessions() as db:
            await db.execute(delete(Message))
            await db.commit()
        self.assertEqual(await self.counts(), (0, 0, 1, 0))

    async def test_agent_session_delete_cascades_to_request(self):
        await self.submit()
        async with self.sessions() as db:
            await db.execute(delete(AgentSession).where(AgentSession.id == 1))
            await db.commit()
        self.assertEqual(await self.counts(), (0, 0, 0, 0))
