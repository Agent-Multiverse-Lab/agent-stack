"""SQLite 验证请求快照、队列顺序与创建运行时的事务回滚。"""

import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.infrastructure.database.base import Base
from backend.infrastructure.database.models import (
    AgentInput,
    AgentInputReceipt,
    AgentRun,
    AgentSession,
    AgentTurn,
    Message,
    ModelProvider,
    Project,
    ToolCall,
)
from backend.services.agent_service.errors import AgentRunConflictError
from backend.services.agent_service.execution import scheduler
from backend.services.agent_service.execution.input_messages import build_agent_input_msg
from backend.services.agent_service.repositories import AgentInputQueueRepository, AgentInputRepository, AgentMessageRepository, AgentRunRepository
from test.support.sqlite import AsyncSessionAdapter


class AgentInputQueueRepositoryTest(unittest.IsolatedAsyncioTestCase):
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
                        Project,
                        AgentSession,
                        AgentTurn,
                        Message,
                        ToolCall,
                        ModelProvider,
                        AgentInputReceipt,
                        AgentRun,
                        AgentInput,
                    )
                ],
            )
        self.db = Session(self.engine, expire_on_commit=False)
        self.addCleanup(self.db.close)
        self.agent_session = AgentSession(
            id=1,
            uid="user-1",
            thread_id="thread-1",
            agent_id="leader",
            title="test",
            config_snapshot={"backend_id": "leader-backend", "model_spec": "test:initial"},
        )
        self.db.add(self.agent_session)
        self.db.flush()
        self.session = AsyncSessionAdapter(self.db)
        self.requests = AgentInputRepository(self.session)
        self.queue = AgentInputQueueRepository(self.session)

    async def _request(self, key, content):
        return await self.requests.create(
            request_id=key, uid="user-1", thread_id="thread-1", agent_id="leader",
            message=build_agent_input_msg(query=content), dispatch_policy="enqueue", status="queued",
            queue_seq=await self.queue.get_next_queue_seq("thread-1"),
            agent_request_config={"config_snapshot": {"backend_id": "leader-backend", "model_spec": "test:initial"}},
        )

    async def test_request_snapshot_survives_session_change_and_rollback_of_run(self):
        self.db.commit()
        await self._request("req", "original")
        self.db.rollback()
        self.assertIsNone(self.db.get(AgentInput, "req"))
        request = await self._request("req", "original")
        self.agent_session.config_snapshot = {"backend_id": "leader-backend", "model_spec": "test:changed"}
        self.db.commit()

        # SQLite 需要显式开启外层写事务，避免 RELEASE SAVEPOINT 自动提交。
        self.db.connection().exec_driver_sql("BEGIN")
        run = await scheduler.dispatch_request_to_run(
            self.session, request=request, agent_session=self.agent_session,
            run_metadata=request.agent_request_config, run_id="run-1", attachments=[],
        )
        self.assertEqual(self.db.get(Message, run.trigger_message_id).content, "original")
        self.db.rollback()
        request = await self.requests.get_by_id("req")
        self.assertEqual(request.agent_request_config, {"config_snapshot": {"backend_id": "leader-backend", "model_spec": "test:initial"}})
        self.assertEqual(self.agent_session.config_snapshot, {"backend_id": "leader-backend", "model_spec": "test:changed"})
        self.assertEqual((request.status, request.content), ("queued", "original"))
        self.assertIsNone(request.dispatched_run_id)
        self.assertEqual(self.db.query(Message).count(), 0)
        self.assertEqual(self.db.query(AgentTurn).count(), 0)
        self.assertIsNone(self.db.get(AgentRun, "run-1"))

    async def test_queue_ordering_position_cancel_failed_and_convert(self):
        for index, content in enumerate(("first enqueue", "second cancel", "third steer"), start=1):
            await self._request(f"req-{index}", content)
        await AgentRunRepository(self.session).create_run(
            run_id="run-active",
            uid="user-1",
            agent_session_id=1,
            thread_id="thread-1",
            agent_slug="leader",
            request_id="blocking",
            trigger_message_id=None,
            agent_status="running",
        )
        self.db.commit()

        # upgrade req-3 -> steer 优先排在队首，COUNT(*) 返回 1/2/3
        self.assertFalse(await self.queue.has_queued_steer_for_thread("thread-1"))
        upgraded = await self.queue.upgrade_queued_to_steer("req-3", uid="user-1")
        self.assertEqual(upgraded.dispatch_policy, "steer")
        self.assertTrue(await self.queue.has_queued_steer_for_thread("thread-1"))
        self.assertIsNone(await self.queue.upgrade_queued_to_steer("req-3", uid="other"))
        self.assertEqual(
            await self.queue.get_queue_position("thread-1", "req-3", uid="user-1"), 1
        )
        self.assertEqual(
            await self.queue.get_queue_position("thread-1", "req-1", uid="user-1"), 2
        )
        self.assertEqual(
            await self.queue.get_queue_position("thread-1", "req-2", uid="user-1"), 3
        )
        self.assertEqual(
            await self.queue.get_queue_position("thread-1", "req-4", uid="user-1"), 0
        )

        # 取消只改变输入，尚无历史消息。
        cancelled = await self.queue.cancel_queued_request("req-2", uid="user-1")
        self.assertEqual(cancelled.status, "cancelled")
        self.db.commit()
        self.assertEqual(self.db.query(Message).count(), 0)

        listed = await self.queue.list_queued_for_thread("thread-1", uid="user-1")
        self.assertEqual([item.request_id for item in listed], ["req-3", "req-1"])
        self.assertEqual(listed[0].content, "third steer")

        # 活跃 Run 冲突时 dispatch_request_to_run 捕获唯一约束冲突并保留 queued
        popped_conflict = await self.queue.pop_next_queued_for_thread("thread-1")
        self.assertIsNone(
            await scheduler.dispatch_request_to_run(self.session,
                request=popped_conflict,
                attachments=[],
                agent_session=self.agent_session,
                run_metadata={"config_snapshot": {"backend_id": "leader-backend", "model_spec": "test:initial"}, "request_id": "req-3"},
                run_id="run-conflict",
            )
        )
        self.assertEqual(self.db.get(AgentInput, "req-3").status, "queued")

        # 阻塞 Run 完成后，pop_next_queued_for_thread 优先弹出 req-3 并写入 dispatched_run_id
        self.db.get(AgentRun, "run-active").agent_status = "completed"
        self.db.commit()

        popped = await self.queue.pop_next_queued_for_thread("thread-1")
        self.assertEqual(popped.request_id, "req-3")
        promoted_run = await scheduler.dispatch_request_to_run(self.session,
            request=popped,
            attachments=[],
            agent_session=self.agent_session,
            run_metadata={"config_snapshot": {"backend_id": "leader-backend", "model_spec": "test:initial"}, "request_id": "req-3"},
            run_id="run-promoted",
        )
        self.db.commit()
        self.assertEqual(promoted_run.id, "run-promoted")
        req_3_db = self.db.get(AgentInput, "req-3")
        self.assertEqual(req_3_db.status, "dispatched")
        self.assertEqual(req_3_db.dispatched_run_id, "run-promoted")
        self.assertIsNotNone(req_3_db.dispatched_at)
        msg_3_db = self.db.get(Message, promoted_run.trigger_message_id)
        self.assertEqual((msg_3_db.content, msg_3_db.request_id), ("third steer", "req-3"))
        self.assertEqual((msg_3_db.status, msg_3_db.agent_run_id), ("completed", "run-promoted"))

        # 派发前失败的输入不写消息。
        failed = await self.queue.mark_failed("req-1", error="模型已停用")
        self.assertEqual(failed.status, "failed")
        self.assertEqual(failed.error, "模型已停用")
        self.db.commit()
        self.assertEqual(self.db.query(Message).count(), 1)
        visible = await AgentMessageRepository(self.session).list_messages(
            agent_session_id=1, limit=10
        )
        self.assertEqual([msg_3_db.id], [item.id for item in visible])
        self.assertIsNone(await self.queue.pop_next_queued_for_thread("thread-1"))

        for item in (req_3_db, failed, cancelled):
            with self.assertRaises(AgentRunConflictError):
                await scheduler.dispatch_request_to_run(
                    self.session, request=item, agent_session=self.agent_session, run_metadata={}, attachments=[],
                )
        self.assertEqual(self.db.query(Message).count(), 1)
