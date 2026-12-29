"""agent_run_request_service 的 SQLite 集成测试。"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import func, select

from backend.infrastructure.database.models import AgentRun, AgentRunRequest, AgentSession, Attachment, Message, MessageAttachment, User
from backend.services.agent_service.errors import AgentRunConflictError
from backend.services.agent_service.execution import requests as agent_run_request_service
from backend.services.agent_service.repositories import AgentRunRepository, AgentRunRequestRepository
from backend.services.agent_service.schemas import QueuedAgentRunResponse, RejectedAgentRunResponse
from test.support.sqlite import SQLiteChatTestCase


class AgentRunRequestServiceTest(SQLiteChatTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.session.get(User, 1)
        self.other_user = self.session.get(User, 2)
        for index, thread_id in enumerate(("thread-1", "thread-2", "thread-other"), 1):
            self.session.add(AgentSession(
                id=index, uid="user-2" if index == 3 else "user-1", thread_id=thread_id,
                agent_id="leader", title=thread_id, agent_session_metadata={"model_spec": "test:initial"},
            ))
        self.session.commit()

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
            db=self.db,
            current_user=current_user,
            request_input=agent_run_request_service.SubmitAgentRunRequestInput(
                **input_values
            ),
        )

    def _counts(self) -> tuple[int, int, int, int]:
        return tuple(
            int(self.session.scalar(select(func.count()).select_from(model)) or 0)
            for model in (AgentRunRequest, Message, AgentRun, MessageAttachment)
        )

    async def test_busy_enqueue_steer_and_queued_retry_idempotency(self):
        await AgentRunRepository(self.db).create_run(
            run_id="blocker",
            thread_id="thread-1",
            agent_session_id=1,
            uid="user-1",
            agent_slug="leader",
            request_id="blocking",
            trigger_message_id=None,
            agent_status="running",
        )
        self.session.commit()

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
                request_events_url="/api/v1/agents/sessions/thread-1/events?input_id=req-enq",
            ),
        )

        steered = await self._submit(
            query="urgent",
            model_spec="test:selected",
            request_metadata={"type": "chat", "request_id": "req-steer"},
            dispatch_policy="steer",
        )
        self.assertEqual(steered.dispatch_policy, "steer")
        self.assertEqual(steered.model_spec, "test:selected")
        self.assertEqual(steered.queue_position, 1)
        self.assertEqual(steered.steering_run_id, "blocker")
        self.assertEqual(
            steered.request_events_url, "/api/v1/agents/sessions/thread-1/events?input_id=req-steer"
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
        req_enq = self.session.get(AgentRunRequest, "req-enq")
        req_steer = self.session.get(AgentRunRequest, "req-steer")
        self.assertEqual((req_enq.status, req_enq.queue_seq), ("queued", 1))
        self.assertEqual((req_steer.status, req_steer.queue_seq), ("queued", 2))
        self.assertEqual(
            self.session.get(Message, req_enq.trigger_message_id).status, "queued"
        )
        self.assertEqual(
            self.session.get(Message, req_steer.trigger_message_id).status, "queued"
        )

    async def test_busy_reject_persists_rejected_and_pending_interaction_raises_conflict(self):
        blocker = await AgentRunRepository(self.db).create_run(
            run_id="blocker",
            thread_id="thread-1",
            agent_session_id=1,
            uid="user-1",
            agent_slug="leader",
            request_id="blocking",
            trigger_message_id=None,
            agent_status="running",
        )
        self.session.commit()

        file_id = str(uuid4())
        source = f"save/attachments/{file_id}"
        self.session.add(Attachment(id=1, file_id=file_id, user_id=1, file_name="note.txt", content_type="text/plain",
                                    file_size=5, object_name=source))
        self.session.commit()
        rejected = await self._submit(
            model_spec="test:selected",
            request_metadata={
                "type": "chat",
                "request_id": "req-rejected",
                "attachment_file_ids": [file_id],
            },
            dispatch_policy="reject",
        )
        self.assertIsInstance(rejected, RejectedAgentRunResponse)
        self.assertEqual(rejected.status, "rejected")
        self.assertEqual(rejected.request_id, "req-rejected")
        self.assertEqual(self._counts(), (1, 1, 1, 0))
        self.assertEqual(self.session.get(Attachment, 1).object_name, source)
        self.assertEqual(
            self.session.get(AgentSession, 1).agent_session_metadata["model_spec"],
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
        self.session.commit()
        for policy in ("enqueue", "reject", "steer"):
            with self.assertRaisesRegex(AgentRunConflictError, "待回答的问题"):
                await self._submit(
                    request_metadata={"type": "chat", "request_id": f"req-{policy}"},
                    dispatch_policy=policy,
                )
        self.assertEqual(self._counts(), (1, 1, 1, 0))

    async def test_paused_queue_blocks_bypass_and_steer_requires_running_chat_run(self):
        failed_run = await AgentRunRepository(self.db).create_run(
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
        self.session.add(old_msg)
        self.session.flush()
        old_req = await AgentRunRequestRepository(self.db).create_agent_run_request(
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
        self.session.commit()

        # 空闲但队列非空且 paused：enqueue 必须排在队尾，不能越过旧队头插队
        queued_next = await self._submit(
            query="newer",
            request_metadata={"type": "chat", "request_id": "req-newer"},
            dispatch_policy="enqueue",
        )
        self.assertIsInstance(queued_next, QueuedAgentRunResponse)
        self.assertEqual(queued_next.queue_position, 2)

        # 空闲但队列非空：reject 必须拒绝落库，不能插队
        rejected = await self._submit(
            query="reject-me",
            request_metadata={"type": "chat", "request_id": "req-rej-paused"},
            dispatch_policy="reject",
        )
        self.assertIsInstance(rejected, RejectedAgentRunResponse)

        # 空闲/paused 下提交 steer 返回 409
        with self.assertRaisesRegex(AgentRunConflictError, "不支持转向"):
            await self._submit(
                query="steer-paused",
                request_metadata={"type": "chat", "request_id": "req-steer-paused"},
                dispatch_policy="steer",
            )

        # pending 或 resume Run 均不可被 steer
        pending_run = await AgentRunRepository(self.db).create_run(
            run_id="run-pending",
            thread_id="thread-2",
            agent_session_id=2,
            uid="user-1",
            agent_slug="leader",
            request_id="req-t2-p",
            trigger_message_id=None,
            agent_status="pending",
        )
        self.session.commit()
        with self.assertRaisesRegex(AgentRunConflictError, "不支持转向"):
            await self._submit(
                thread_id="thread-2",
                request_metadata={"type": "chat", "request_id": "req-steer-pending"},
                dispatch_policy="steer",
            )
        pending_run.agent_status = "running"
        pending_run.run_type = "resume"
        self.session.commit()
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
        agent_session = self.session.get(AgentSession, 2)
        agent_session.agent_session_metadata = {}
        self.session.commit()
        with self.assertRaisesRegex(ValueError, "未指定模型"):
            await self._submit(
                thread_id="thread-2",
                request_metadata={"type": "chat", "request_id": "req-no-model"},
            )
        agent_session.agent_session_metadata = {"model_spec": "test:initial"}
        self.session.commit()

        existing = await AgentRunRepository(self.db).create_run(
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
        self.session.add(msg)
        self.session.flush()
        await AgentRunRequestRepository(self.db).create_agent_run_request(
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
        self.session.commit()

        returned = await self._submit(
            request_metadata={"type": "chat", "request_id": "req-done"}
        )
        self.assertEqual(returned.id, existing.id)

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
