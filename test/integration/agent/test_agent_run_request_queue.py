"""SQLite 验证请求快照、队列顺序与创建运行时的事务回滚。"""

import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.infrastructure.database.base import Base
from backend.infrastructure.database.models import (
    AgentInputReceipt,
    AgentRun,
    AgentRunRequest,
    AgentSession,
    AgentTurn,
    Message,
    ModelProvider,
    Project,
    ToolCall,
)
from backend.services.agent_service.execution import scheduler
from backend.services.agent_service.repositories import AgentMessageRepository, AgentRunRepository, AgentRunRequestQueueRepository, AgentRunRequestRepository
from test.support.sqlite import AsyncSessionAdapter


class AgentRunRequestQueueRepositoryTest(unittest.IsolatedAsyncioTestCase):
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
                        AgentRunRequest,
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
            agent_session_metadata={"model_spec": "test:initial"},
        )
        self.db.add(self.agent_session)
        self.db.flush()
        self.session = AsyncSessionAdapter(self.db)
        self.requests = AgentRunRequestRepository(self.session)
        self.queue = AgentRunRequestQueueRepository(self.session)

    def _add_message(self, content: str, *, status: str = "queued") -> Message:
        msg = Message(agent_session_id=1, role="user", content=content, status=status)
        self.db.add(msg)
        self.db.flush()
        return msg

    async def _request(self, key, message, status="queued"):
        return await self.requests.create_agent_run_request(
            request_id=key, uid="user-1", thread_id="thread-1", agent_id="leader",
            trigger_message_id=message.id, dispatch_policy="enqueue", status=status,
            queue_seq=await self.queue.get_next_queue_seq("thread-1") if status == "queued" else None,
            agent_request_config={"model_spec": "test:initial"},
        )

    async def test_request_snapshot_survives_session_change_and_rollback_of_run(self):
        message = self._add_message("original", status="completed")
        self.db.commit()
        await self._request("req", message)
        self.db.rollback()
        self.assertIsNone(self.db.get(AgentRunRequest, "req"))
        await self._request("req", message)
        self.agent_session.agent_session_metadata = {"model_spec": "test:changed"}
        self.db.commit()

        run = await AgentRunRepository(self.session).create_run(
            run_id="run-1", uid="user-1", agent_session_id=1, thread_id="thread-1",
            agent_slug="leader", request_id="req", trigger_message_id=message.id,
        )
        await AgentMessageRepository(self.session).bind_input_message_to_run(run)
        self.db.rollback()
        request = await self.requests.get_run_request_by_request_id("req")
        self.assertEqual(request.agent_request_config, {"model_spec": "test:initial"})
        self.assertEqual(self.agent_session.agent_session_metadata, {"model_spec": "test:changed"})
        self.assertEqual(request.trigger_message_id, message.id)
        self.assertIsNone(message.agent_run_id)
        self.assertIsNone(self.db.get(AgentRun, "run-1"))

    async def test_queue_ordering_position_cancel_failed_and_convert(self):
        msg_1 = self._add_message("first enqueue")
        msg_2 = self._add_message("second cancel")
        msg_3 = self._add_message("third steer")
        msg_4 = self._add_message("direct", status="completed")

        for index, msg in enumerate((msg_1, msg_2, msg_3), start=1):
            await self._request(f"req-{index}", msg)
        req_4 = await self._request("req-4", msg_4, status="dispatched")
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

        # cancel req-2 同时软取消关联 Message
        cancelled = await self.queue.cancel_queued_request("req-2", uid="user-1")
        self.assertEqual(cancelled.status, "cancelled")
        self.db.commit()
        self.assertEqual(self.db.get(Message, msg_2.id).status, "cancelled")

        listed = await self.queue.list_queued_for_thread("thread-1", uid="user-1")
        self.assertEqual([item.request_id for item in listed], ["req-3", "req-1"])
        self.assertEqual(listed[0].trigger_message.content, "third steer")

        # 活跃 Run 冲突时 dispatch_request_to_run 捕获唯一约束冲突并保留 queued
        popped_conflict = await self.queue.pop_next_queued_for_thread("thread-1")
        self.assertIsNone(
            await scheduler.dispatch_request_to_run(self.session,
                request=popped_conflict,
                agent_session=self.agent_session,
                run_metadata={"model_spec": "test:initial", "request_id": "req-3"},
                run_id="run-conflict",
            )
        )
        self.assertEqual(self.db.get(AgentRunRequest, "req-3").status, "queued")

        # 阻塞 Run 完成后，pop_next_queued_for_thread 优先弹出 req-3 并写入 dispatched_run_id
        self.db.get(AgentRun, "run-active").agent_status = "completed"
        self.db.commit()

        popped = await self.queue.pop_next_queued_for_thread("thread-1")
        self.assertEqual(popped.request_id, "req-3")
        promoted_run = await scheduler.dispatch_request_to_run(self.session,
            request=popped,
            agent_session=self.agent_session,
            run_metadata={"model_spec": "test:initial", "request_id": "req-3"},
            run_id="run-promoted",
        )
        self.db.commit()
        self.assertEqual(promoted_run.id, "run-promoted")
        req_3_db = self.db.get(AgentRunRequest, "req-3")
        self.assertEqual(req_3_db.status, "dispatched")
        self.assertEqual(req_3_db.dispatched_run_id, "run-promoted")
        self.assertIsNotNone(req_3_db.dispatched_at)
        msg_3_db = self.db.get(Message, msg_3.id)
        self.assertEqual((msg_3_db.status, msg_3_db.agent_run_id), ("completed", "run-promoted"))

        # mark_failed 收敛毒丸并隐藏其未绑定消息
        failed = await self.queue.mark_failed("req-1", error="模型已停用")
        self.assertEqual(failed.status, "failed")
        self.assertEqual(failed.error, "模型已停用")
        self.db.commit()
        self.assertEqual(self.db.get(Message, msg_1.id).status, "failed")
        visible = await AgentMessageRepository(self.session).list_messages(
            agent_session_id=1, limit=10
        )
        self.assertCountEqual([msg_3.id, msg_4.id], [item.id for item in visible])
        self.assertIsNone(await self.queue.pop_next_queued_for_thread("thread-1"))

        # 非 queued 请求直接转换仅绑定 Message.agent_run_id
        self.db.get(AgentRun, "run-promoted").agent_status = "completed"
        turn = self.db.get(AgentTurn, promoted_run.turn_id)
        turn.status, turn.finished_at = "completed", turn.created_at
        self.db.commit()
        direct_run = await scheduler.dispatch_request_to_run(self.session,
            request=req_4,
            agent_session=self.agent_session,
            run_metadata={"model_spec": "test:initial", "request_id": "req-4"},
            run_id="run-direct",
        )
        self.db.commit()
        self.db.expire_all()
        self.assertEqual(self.db.get(Message, msg_4.id).agent_run_id, direct_run.id)
