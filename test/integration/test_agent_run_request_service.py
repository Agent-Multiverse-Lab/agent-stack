"""agent_run_request_service 的 SQLite 集成测试。"""

import unittest
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from backend.agents.repositories import AgentRunRepository, AgentRunRequestRepository
from backend.agents.services import request_queue_service as agent_run_request_queue_service
from backend.agents.services import request_service as agent_run_request_service
from backend.api.entities.agent import QueuedAgentRunResponse, RejectedAgentRunResponse
from backend.database.base import Base
from backend.database.models import (
    Agent,
    AgentRun,
    AgentRunExecution,
    AgentRunRequest,
    AgentSession,
    AgentTurn,
    Attachment,
    Message,
    MessageAttachment,
    Project,
    ToolCall,
    User,
)
from backend.exception import AgentRunConflictError
from backend.service import attachment_service
from backend.workspace.bindings import user_workspace
from test.support.workspace import project_session


def _sqlite_async_adapter(db: Session):
    class AsyncSessionAdapter:
        def add(self, value):
            db.add(value)

        def add_all(self, values):
            db.add_all(values)

        async def get(self, model, key):
            return db.get(model, key)

        async def execute(self, statement):
            return db.execute(statement)

        async def scalar(self, statement):
            return db.scalar(statement)

        async def flush(self):
            db.flush()

        async def commit(self):
            db.commit()

        async def rollback(self):
            db.rollback()

        @asynccontextmanager
        async def begin_nested(self):
            with db.begin_nested():
                yield

    return AsyncSessionAdapter()


class AgentRunRequestServiceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        with self.engine.begin() as connection:
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            Base.metadata.create_all(
                connection,
                tables=[
                    model.__table__
                    for model in (
                        User,
                        Agent,
                        Project,
                        AgentSession,
                        AgentTurn,
                        Message,
                        Attachment,
                        MessageAttachment,
                        ToolCall,
                        AgentRun,
                        AgentRunExecution,
                        AgentRunRequest,
                    )
                ],
            )
        self.db = Session(self.engine, expire_on_commit=False)
        self.addCleanup(self.db.close)

        self.file_id = str(uuid4())
        self.source = f"save/attachments/{self.file_id}"
        self.target = f"save/thread-1/attachments/{self.file_id}"
        self.db.add_all(
            [
                User(
                    id=7,
                    uid="user-1",
                    email="user1@example.test",
                    password_hash="unused",
                ),
                User(
                    id=8,
                    uid="user-2",
                    email="user2@example.test",
                    password_hash="unused",
                ),
                Agent(
                    slug="leader",
                    backend_id="test",
                    name="Leader",
                    internal_only=False,
                    enabled=True,
                    agent_config={"model_spec": "test:initial"},
                ),
                project_session(self,
                    id=1,
                    uid="user-1",
                    thread_id="thread-1",
                    agent_id="leader",
                    title="test",
                    agent_session_metadata={
                        "model_spec": "test:initial",
                        "workspace": "demo",
                    },
                ),
                project_session(self,
                    id=2,
                    uid="user-1",
                    thread_id="thread-2",
                    agent_id="leader",
                    title="test-2",
                    agent_session_metadata={"model_spec": "test:initial"},
                ),
                project_session(self,
                    id=3,
                    uid="user-2",
                    thread_id="thread-other",
                    agent_id="leader",
                    title="other",
                    agent_session_metadata={"model_spec": "test:initial"},
                ),
            ]
        )
        self.db.flush()
        self.db.add(
            Attachment(
                id=1,
                file_id=self.file_id,
                user_id=7,
                file_name="note.txt",
                content_type="text/plain",
                file_size=5,
                object_name=self.source,
            )
        )
        self.db.commit()

        self.session = _sqlite_async_adapter(self.db)
        self.user = SimpleNamespace(id=7, uid="user-1")
        self.other_user = SimpleNamespace(id=8, uid="user-2")
        async def _resolve(_db, model_ref, *, category):
            if not model_ref:
                raise ValueError("未指定模型")
            return SimpleNamespace(model_ref=model_ref, category=category)

        self.enqueue_mock = AsyncMock()
        self.resolve_mock = AsyncMock(side_effect=_resolve)
        self.storage = SimpleNamespace(acopy_file=AsyncMock(), adelete_file=AsyncMock())

        for p in (
            patch.object(
                agent_run_request_service, "enqueue_agent_run", self.enqueue_mock
            ),
            patch.object(
                agent_run_request_service, "get_enabled_model", self.resolve_mock
            ),
            patch.object(
                agent_run_request_queue_service, "get_enabled_model", self.resolve_mock
            ),
            patch.object(
                agent_run_request_queue_service, "enqueue_agent_run", self.enqueue_mock
            ),
            patch.object(attachment_service, "get_storage", return_value=self.storage),
            patch.object(agent_run_request_queue_service.logger, "exception"),
        ):
            p.start()
            self.addCleanup(p.stop)

    async def _submit(self, **overrides):
        current_user = overrides.pop("current_user", self.user)
        input_values = {
            "query": "分析附件",
            "agent_id": "leader",
            "thread_id": "thread-1",
            "request_metadata": {"type": "chat", "request_id": "req-1"},
            "image_content": None,
            "dispatch_policy": "enqueue",
        }
        input_values.update(overrides)
        return await agent_run_request_service.submit_agent_run_request(
            db=self.session,
            current_user=current_user,
            request_input=agent_run_request_service.SubmitAgentRunRequestInput(
                **input_values
            ),
        )

    def _counts(self) -> tuple[int, int, int, int]:
        return tuple(
            int(self.db.scalar(select(func.count()).select_from(model)) or 0)
            for model in (AgentRunRequest, Message, AgentRun, MessageAttachment)
        )

    async def test_missing_workdir_blocks_run_before_any_enqueue(self):
        project = self.db.scalar(select(Project).where(Project.project_id == self.db.get(AgentSession, 1).project_id))
        path = user_workspace("user-1") / project.workdir_path
        path.rename(path.with_name("moved"))
        with self.assertRaisesRegex(AgentRunConflictError, "恢复原目录"):
            await self._submit()
        self.assertEqual(self._counts(), (0, 0, 0, 0))
        self.enqueue_mock.assert_not_awaited()
        self.assertFalse(path.exists())

    async def test_worker_materializes_only_committed_user_files_and_protects_edits(self):
        await self._submit(request_metadata={"type": "chat", "request_id": "request", "attachment_file_ids": [self.file_id]})
        request = self.db.get(AgentRunRequest, "request")
        project = self.db.scalar(select(Project).where(Project.project_id == self.db.get(AgentSession, 1).project_id))
        self.storage.adownload_file = AsyncMock(return_value=b"hello")
        args = dict(uid="user-1", user_id=7, message_id=request.trigger_message_id, file_ids=[self.file_id], workdir=project.workdir_path)
        with self.assertRaises(ValueError):
            await attachment_service.materialize_attachments(self.session, **(args | {"user_id": 8}))
        self.storage.adownload_file.assert_not_awaited()
        paths = await attachment_service.materialize_attachments(self.session, **args)
        relative = f"{project.workdir_path}/uploads/{self.file_id}/note.txt"
        self.assertEqual(paths, [f"/home/user/workspace/{relative}"])
        self.assertEqual(paths, await attachment_service.materialize_attachments(self.session, **args))
        saved = user_workspace("user-1") / relative
        self.assertEqual(saved.read_bytes(), b"hello")
        saved.write_bytes(b"edits")
        with self.assertRaisesRegex(ValueError, "已修改"):
            await attachment_service.materialize_attachments(self.session, **args)
        self.assertEqual(saved.read_bytes(), b"edits")

    async def test_idle_direct_submission_persists_model_attachments_message_and_run(
        self,
    ):
        run = await self._submit(
            model_spec="test:switched",
            request_metadata={
                "type": "chat",
                "request_id": "req-idle",
                "attachment_file_ids": [self.file_id],
                "source": "web",
            },
        )
        self.assertIsInstance(run, AgentRun)
        self.assertEqual(run.agent_status, "pending")
        self.assertEqual(
            run.run_metadata,
            {
                "model_spec": "test:switched",
                "request_id": "req-idle",
            },
        )
        self.db.expire_all()

        agent_session = self.db.get(AgentSession, 1)
        self.assertEqual(agent_session.agent_session_metadata["model_spec"], "test:switched")
        request = self.db.get(AgentRunRequest, "req-idle")
        self.assertEqual(request.agent_request_config, {"model_spec": "test:switched"})
        self.assertEqual(request.status, "dispatched")
        self.assertEqual(request.queue_seq, 1)
        self.assertEqual(request.dispatched_run_id, run.id)
        self.assertIsNotNone(request.dispatched_at)
        message = self.db.get(Message, request.trigger_message_id)
        self.assertEqual(message.status, "completed")
        self.assertEqual(message.agent_run_id, run.id)
        self.assertEqual(message.message_type, "multimodal")
        self.assertEqual(
            message.msg_metadata,
            {"attachment_file_ids": [self.file_id], "source": "web"},
        )
        self.assertEqual(self._counts(), (1, 1, 1, 1))
        self.storage.acopy_file.assert_awaited_once_with(
            attachment_service.ATTACHMENT_BUCKET_NAME,
            self.source,
            self.target,
        )
        self.storage.adelete_file.assert_awaited_once_with(
            attachment_service.ATTACHMENT_BUCKET_NAME,
            self.source,
        )
        self.enqueue_mock.assert_awaited_once_with(str(run.id))

    async def test_create_agent_run_request_direct_sets_queue_seq_for_active_run(self):
        agent_session = self.db.get(AgentSession, 1)
        blocker = await AgentRunRepository(self.session).create_run(
            run_id="run-active",
            thread_id="thread-1",
            agent_session_id=1,
            uid="user-1",
            agent_slug="leader",
            request_id="blocking",
            trigger_message_id=None,
            agent_status="running",
        )
        copied: list[tuple[str, str]] = []
        queued_req, resolved_model_ref = await agent_run_request_service.create_agent_run_request(
            db=self.session,
            agent_session=agent_session,
            uid="user-1",
            user_id=7,
            agent_id="leader",
            thread_id="thread-1",
            request_id="req-direct-1",
            query="hello",
            request_metadata={"type": "chat", "attachment_file_ids": [self.file_id]},
            image_content=None,
            dispatch_policy="enqueue",
            active_run=blocker,
            copied_objects=copied,
        )
        self.db.commit()
        self.assertEqual(resolved_model_ref, "test:initial")
        self.assertEqual(copied, [(self.source, self.target)])
        self.assertEqual(queued_req.status, "queued")
        self.assertEqual(queued_req.queue_seq, 1)
        self.assertEqual(
            self.db.get(Message, queued_req.trigger_message_id).status, "queued"
        )

    async def test_busy_enqueue_steer_and_queued_retry_idempotency(self):
        await AgentRunRepository(self.session).create_run(
            run_id="blocker",
            thread_id="thread-1",
            agent_session_id=1,
            uid="user-1",
            agent_slug="leader",
            request_id="blocking",
            trigger_message_id=None,
            agent_status="running",
        )
        self.db.commit()

        enqueued = await self._submit(
            query="first",
            request_metadata={"type": "chat", "request_id": "req-enq"},
            dispatch_policy="enqueue",
        )
        self.assertEqual(
            enqueued,
            QueuedAgentRunResponse(
                thread_id="thread-1",
                dispatch_policy="enqueue",
                request_id="req-enq",
                model_spec="test:initial",
                queue_position=1,
                request_events_url="/api/agent/runs/requests/req-enq/events",
            ),
        )

        steered = await self._submit(
            query="urgent",
            model_spec="test:switched",
            request_metadata={"type": "chat", "request_id": "req-steer"},
            dispatch_policy="steer",
        )
        self.assertEqual(steered.dispatch_policy, "steer")
        self.assertEqual(steered.model_spec, "test:switched")
        self.assertEqual(steered.queue_position, 1)
        self.assertEqual(steered.steering_run_id, "blocker")
        self.assertEqual(
            steered.request_events_url, "/api/agent/runs/requests/req-steer/events"
        )

        # 同线程第二条 steer 返回冲突
        with self.assertRaisesRegex(AgentRunConflictError, "已有等待执行的转向请求"):
            await self._submit(
                query="urgent-2",
                request_metadata={"type": "chat", "request_id": "req-steer-2"},
                dispatch_policy="steer",
            )

        retried = await self._submit(
            query="ignored-retry",
            model_spec="test:changed",
            request_metadata={"type": "chat", "request_id": "req-enq"},
            dispatch_policy="enqueue",
        )
        self.assertEqual(retried.request_id, "req-enq")
        self.assertEqual(retried.model_spec, "test:initial")
        self.assertEqual(retried.queue_position, 2)

        self.assertEqual(self._counts(), (2, 2, 1, 0))
        req_enq = self.db.get(AgentRunRequest, "req-enq")
        req_steer = self.db.get(AgentRunRequest, "req-steer")
        self.assertEqual((req_enq.status, req_enq.queue_seq), ("queued", 1))
        self.assertEqual((req_steer.status, req_steer.queue_seq), ("queued", 2))
        self.assertEqual(
            self.db.get(Message, req_enq.trigger_message_id).status, "queued"
        )
        self.assertEqual(
            self.db.get(Message, req_steer.trigger_message_id).status, "queued"
        )
        self.enqueue_mock.assert_not_awaited()

    async def test_busy_reject_persists_rejected_and_pending_interaction_raises_conflict(self):
        blocker = await AgentRunRepository(self.session).create_run(
            run_id="blocker",
            thread_id="thread-1",
            agent_session_id=1,
            uid="user-1",
            agent_slug="leader",
            request_id="blocking",
            trigger_message_id=None,
            agent_status="running",
        )
        self.db.commit()

        rejected = await self._submit(
            model_spec="test:switched",
            request_metadata={
                "type": "chat",
                "request_id": "req-rejected",
                "attachment_file_ids": [self.file_id],
            },
            dispatch_policy="reject",
        )
        self.assertIsInstance(rejected, RejectedAgentRunResponse)
        self.assertEqual(rejected.status, "rejected")
        self.assertEqual(rejected.request_id, "req-rejected")
        self.assertEqual(self._counts(), (1, 1, 1, 0))
        self.storage.acopy_file.assert_not_awaited()
        self.assertEqual(
            self.db.get(AgentSession, 1).agent_session_metadata["model_spec"],
            "test:initial",
        )
        # 幂等重放返回同一 rejected 视图
        replayed = await self._submit(
            request_metadata={"type": "chat", "request_id": "req-rejected"},
            dispatch_policy="reject",
        )
        self.assertEqual(replayed, rejected)
        self.assertEqual(self._counts(), (1, 1, 1, 0))

        blocker.agent_status = "interrupted"
        self.db.commit()
        for policy in ("enqueue", "reject", "steer"):
            with self.assertRaisesRegex(AgentRunConflictError, "待回答的问题"):
                await self._submit(
                    request_metadata={"type": "chat", "request_id": f"req-{policy}"},
                    dispatch_policy=policy,
                )
        self.assertEqual(self._counts(), (1, 1, 1, 0))
        self.enqueue_mock.assert_not_awaited()

    async def test_paused_queue_blocks_bypass_and_steer_requires_running_chat_run(self):
        failed_run = await AgentRunRepository(self.session).create_run(
            run_id="run-failed",
            thread_id="thread-1",
            agent_session_id=1,
            uid="user-1",
            agent_slug="leader",
            request_id="req-0",
            trigger_message_id=None,
            agent_status="failed",
        )
        failed_at = datetime.now(UTC)
        failed_run.finished_at = failed_at
        old_msg = Message(agent_session_id=1, role="user", content="older", status="queued")
        self.db.add(old_msg)
        self.db.flush()
        old_req = await AgentRunRequestRepository(self.session).create_agent_run_request(
            request_id="req-old",
            uid="user-1",
            thread_id="thread-1",
            agent_id="leader",
            trigger_message_id=old_msg.id,
            dispatch_policy="enqueue",
            status="queued",
            queue_seq=1,
            agent_request_config={"model_spec": "test:initial"},
        )
        old_req.created_at = failed_at - timedelta(seconds=5)
        self.db.commit()

        # 空闲但队列非空且 paused：enqueue 必须排在队尾，不能越过旧队头插队
        queued_next = await self._submit(
            query="newer",
            request_metadata={"type": "chat", "request_id": "req-newer"},
            dispatch_policy="enqueue",
        )
        self.assertIsInstance(queued_next, QueuedAgentRunResponse)
        self.assertEqual(queued_next.queue_position, 2)
        self.enqueue_mock.assert_not_awaited()

        # 空闲但队列非空：reject 必须拒绝落库，不能插队
        rejected = await self._submit(
            query="reject-me",
            request_metadata={"type": "chat", "request_id": "req-rej-paused"},
            dispatch_policy="reject",
        )
        self.assertIsInstance(rejected, RejectedAgentRunResponse)
        self.enqueue_mock.assert_not_awaited()

        # 空闲/paused 下提交 steer 返回 409
        with self.assertRaisesRegex(AgentRunConflictError, "不支持转向"):
            await self._submit(
                query="steer-paused",
                request_metadata={"type": "chat", "request_id": "req-steer-paused"},
                dispatch_policy="steer",
            )

        # pending 或 resume Run 均不可被 steer
        pending_run = await AgentRunRepository(self.session).create_run(
            run_id="run-pending",
            thread_id="thread-2",
            agent_session_id=2,
            uid="user-1",
            agent_slug="leader",
            request_id="req-t2-p",
            trigger_message_id=None,
            agent_status="pending",
        )
        self.db.commit()
        with self.assertRaisesRegex(AgentRunConflictError, "不支持转向"):
            await self._submit(
                thread_id="thread-2",
                request_metadata={"type": "chat", "request_id": "req-steer-pending"},
                dispatch_policy="steer",
            )
        pending_run.agent_status = "running"
        pending_run.run_type = "resume"
        self.db.commit()
        with self.assertRaisesRegex(AgentRunConflictError, "不支持转向"):
            await self._submit(
                thread_id="thread-2",
                request_metadata={"type": "chat", "request_id": "req-steer-resume"},
                dispatch_policy="steer",
            )

    async def test_idempotency_conflicts_and_validation(self):
        with self.assertRaises(ValueError):
            await self._submit(thread_id="")
        with self.assertRaises(ValueError):
            await self._submit(request_metadata={"type": "resume", "request_id": "r"})
        with self.assertRaises(ValueError):
            await self._submit(dispatch_policy="invalid")
        with self.assertRaises(ValueError):
            await self._submit(model_spec=123)
        for forbidden_key in ("model", "model_spec"):
            with self.subTest(forbidden_key=forbidden_key), self.assertRaisesRegex(ValueError, "顶层 model_spec"):
                await self._submit(request_metadata={"type": "chat", forbidden_key: "test:initial"})
        agent_session = self.db.get(AgentSession, 2)
        agent_session.agent_session_metadata = {}
        self.db.commit()
        with self.assertRaisesRegex(ValueError, "未指定模型"):
            await self._submit(
                thread_id="thread-2",
                request_metadata={"type": "chat", "request_id": "req-no-model"},
            )
        agent_session.agent_session_metadata = {"model_spec": "test:initial"}
        self.db.commit()

        existing = await AgentRunRepository(self.session).create_run(
            run_id="run-done",
            thread_id="thread-1",
            agent_session_id=1,
            uid="user-1",
            agent_slug="leader",
            request_id="req-done",
            trigger_message_id=None,
            agent_status="completed",
        )
        msg = Message(
            agent_session_id=1, role="user", content="cancelled", status="cancelled"
        )
        self.db.add(msg)
        self.db.flush()
        await AgentRunRequestRepository(self.session).create_agent_run_request(
            request_id="req-cancelled",
            uid="user-1",
            thread_id="thread-1",
            agent_id="leader",
            trigger_message_id=msg.id,
            dispatch_policy="enqueue",
            status="cancelled",
            queue_seq=1,
            agent_request_config={"model_spec": "test:initial"},
        )
        self.db.commit()

        returned = await self._submit(
            request_metadata={"type": "chat", "request_id": "req-done"}
        )
        self.assertEqual(returned.id, existing.id)
        self.enqueue_mock.assert_not_awaited()

        with self.assertRaisesRegex(AgentRunConflictError, "request_id 已被其他请求使用"):
            await self._submit(
                thread_id="thread-2",
                request_metadata={"type": "chat", "request_id": "req-done"},
            )
        with self.assertRaisesRegex(AgentRunConflictError, "request_id 已被其他请求使用"):
            await self._submit(
                current_user=self.other_user,
                thread_id="thread-other",
                request_metadata={"type": "chat", "request_id": "req-done"},
            )
        with self.assertRaisesRegex(AgentRunConflictError, "请求已从等待区取消"):
            await self._submit(
                request_metadata={"type": "chat", "request_id": "req-cancelled"}
            )

    async def test_rollback_cleans_copied_target_without_deleting_source(self):
        with patch.object(
            AgentRunRequestRepository,
            "create_agent_run_request",
            AsyncMock(side_effect=RuntimeError("create failed")),
        ):
            with self.assertRaisesRegex(RuntimeError, "create failed"):
                await self._submit(
                    model_spec="test:switched",
                    request_metadata={
                        "type": "chat",
                        "request_id": "req-fail",
                        "attachment_file_ids": [self.file_id],
                    },
                )
        self.db.expire_all()
        self.assertEqual(self._counts(), (0, 0, 0, 0))
        self.assertEqual(self.db.get(Attachment, 1).object_name, self.source)
        self.assertEqual(
            self.db.get(AgentSession, 1).agent_session_metadata["model_spec"], "test:initial"
        )
        self.storage.adelete_file.assert_awaited_once_with(
            attachment_service.ATTACHMENT_BUCKET_NAME,
            self.target,
        )
        self.enqueue_mock.assert_not_awaited()

    async def test_enqueue_failure_after_commit_marks_unclaimed_run_failed(self):
        self.enqueue_mock.side_effect = RuntimeError("redis unavailable")
        run = await self._submit(
            request_metadata={"type": "chat", "request_id": "req-enqueue-fail"}
        )
        self.assertEqual(run.agent_status, "failed")
        self.assertEqual(run.error_type, "RuntimeError")
        self.assertIn("redis unavailable", run.error)

        self.db.expire_all()
        persisted = self.db.get(AgentRun, run.id)
        self.assertEqual(persisted.agent_status, "failed")
        self.assertEqual(persisted.error_type, "RuntimeError")
        self.enqueue_mock.assert_awaited_once_with(str(run.id))


if __name__ == "__main__":
    unittest.main()
