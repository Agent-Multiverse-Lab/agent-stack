"""AgentRunRequestQueueRepository 与 agent_run_request_queue_service 的 SQLite 集成测试。"""

import json
import unittest
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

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
    Project,
    ToolCall,
)
from backend.services.agent_service.errors import AgentRunConflictError
from backend.services.agent_service.execution import request_queue as agent_run_request_queue_service
from backend.services.agent_service.execution import scheduler
from backend.services.agent_service.repositories import AgentMessageRepository, AgentRunRepository, AgentRunRequestQueueRepository, AgentRunRequestRepository
from test.support.sqlite import AsyncSessionAdapter as _sqlite_async_adapter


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
        self.session = _sqlite_async_adapter(self.db)
        self.requests = AgentRunRequestRepository(self.session)
        self.queue = AgentRunRequestQueueRepository(self.session)

    def _add_message(self, content: str, *, status: str = "queued") -> Message:
        msg = Message(agent_session_id=1, role="user", content=content, status=status)
        self.db.add(msg)
        self.db.flush()
        return msg

    async def test_queue_ordering_position_cancel_failed_and_convert(self):
        msg_1 = self._add_message("first enqueue")
        msg_2 = self._add_message("second cancel")
        msg_3 = self._add_message("third steer")
        msg_4 = self._add_message("direct", status="completed")

        await self.requests.create_agent_run_request(
            request_id="req-1",
            uid="user-1",
            thread_id="thread-1",
            agent_id="leader",
            trigger_message_id=msg_1.id,
            dispatch_policy="enqueue",
            status="queued",
            queue_seq=await self.queue.get_next_queue_seq("thread-1"),
            agent_request_config={"model_spec": "test:initial"},
        )
        await self.requests.create_agent_run_request(
            request_id="req-2",
            uid="user-1",
            thread_id="thread-1",
            agent_id="leader",
            trigger_message_id=msg_2.id,
            dispatch_policy="enqueue",
            status="queued",
            queue_seq=await self.queue.get_next_queue_seq("thread-1"),
            agent_request_config={"model_spec": "test:initial"},
        )
        await self.requests.create_agent_run_request(
            request_id="req-3",
            uid="user-1",
            thread_id="thread-1",
            agent_id="leader",
            trigger_message_id=msg_3.id,
            dispatch_policy="enqueue",
            status="queued",
            queue_seq=await self.queue.get_next_queue_seq("thread-1"),
            agent_request_config={"model_spec": "test:initial"},
        )
        req_4 = await self.requests.create_agent_run_request(
            request_id="req-4",
            uid="user-1",
            thread_id="thread-1",
            agent_id="leader",
            trigger_message_id=msg_4.id,
            dispatch_policy="enqueue",
            status="dispatched",
            agent_request_config={"model_spec": "test:initial"},
        )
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
        self.assertNotIn(msg_1.id, [item.id for item in visible])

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


class AgentRunRequestQueueServiceTest(unittest.IsolatedAsyncioTestCase):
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
                        AgentInputReceipt,
                        AgentRun,
                        AgentRunRequest,
                    )
                ],
            )
        self.db = Session(self.engine, expire_on_commit=False)
        self.addCleanup(self.db.close)
        self.db.add_all(
            [
                AgentSession(
                    id=1,
                    uid="user-1",
                    thread_id="thread-1",
                    agent_id="leader",
                    title="test",
                    agent_session_metadata={"model_spec": "test:initial"},
                ),
                AgentSession(
                    id=2,
                    uid="user-1",
                    thread_id="thread-2",
                    agent_id="leader",
                    title="test-2",
                    agent_session_metadata={"model_spec": "test:initial"},
                ),
            ]
        )
        self.db.flush()
        self.session = _sqlite_async_adapter(self.db)
        self.user = SimpleNamespace(id=7, uid="user-1")
        self.other = SimpleNamespace(id=8, uid="user-2")
        self.enqueue_mock = AsyncMock()
        self.resolve_mock = AsyncMock(
            side_effect=lambda _db, model_ref, *, category: SimpleNamespace(
                model_ref=model_ref, category=category
            )
        )

        @asynccontextmanager
        async def fake_ctx():
            yield self.session

        for p in (
            patch.object(scheduler, "session_context", fake_ctx),
            patch.object(agent_run_request_queue_service, "session_context", fake_ctx),
            patch.object(scheduler, "enqueue_agent_run", self.enqueue_mock),
            patch.object(scheduler, "get_enabled_model", self.resolve_mock),
        ):
            p.start()
            self.addCleanup(p.stop)

    async def _add_queued(
        self,
        request_id: str,
        *,
        thread_id: str = "thread-1",
        agent_session_id: int = 1,
        content: str = "queued",
        queue_seq: int = 1,
        policy: str = "enqueue",
        model_spec: str = "test:initial",
        created_at: datetime | None = None,
    ) -> AgentRunRequest:
        msg = Message(
            agent_session_id=agent_session_id, role="user", content=content, status="queued"
        )
        self.db.add(msg)
        self.db.flush()
        req = await AgentRunRequestRepository(self.session).create_agent_run_request(
            request_id=request_id,
            uid="user-1",
            thread_id=thread_id,
            agent_id="leader",
            trigger_message_id=msg.id,
            dispatch_policy=policy,
            status="queued",
            queue_seq=queue_seq,
            agent_request_config={"model_spec": model_spec},
        )
        if created_at is not None:
            req.created_at = created_at
            self.db.flush()
        return req

    async def test_queue_control_receipts_bind_command_and_input(self):
        await self._add_queued("first", queue_seq=1)
        await self._add_queued("last", queue_seq=2)
        await AgentRunRepository(self.session).create_run(
            run_id="owner", uid="user-1", agent_session_id=1, thread_id="thread-1", agent_slug="leader",
            request_id="active", trigger_message_id=None, agent_status="running",
        )
        self.db.commit()
        for command, key, request_id in [
            (agent_run_request_queue_service.steer_queued_request, "promote", "first"),
            (agent_run_request_queue_service.cancel_queued_request, "cancel", "last"),
        ]:
            args = dict(db=self.session, current_user=self.user, request_id=request_id, idempotency_key=key)
            initial = await command(**args)
            self.assertEqual(await command(**args), initial)
        with self.assertRaisesRegex(AgentRunConflictError, "Idempotency-Key"):
            await agent_run_request_queue_service.cancel_queued_request(
                db=self.session, current_user=self.user, request_id="last", idempotency_key="promote",
            )

    async def test_dispatch_cancel_and_steer_services(self):
        await self._add_queued("req-1", content="one", queue_seq=1)
        await self._add_queued("req-2", content="two", queue_seq=2)
        await self._add_queued("req-3", content="three", queue_seq=3)
        blocker = await AgentRunRepository(self.session).create_run(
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

        # 他人取消返回 404 (LookupError)
        with self.assertRaises(LookupError):
            await agent_run_request_queue_service.cancel_queued_request(
                db=self.session, current_user=self.other, request_id="req-1",
            )

        # 会话忙碌：dispatch 不出队；steer 原地升级返回 202，重复升级幂等，第二条 steer 冲突
        self.assertIsNone(
            await scheduler.dispatch_next_queued_request("thread-1")
        )
        upgraded = await agent_run_request_queue_service.steer_queued_request(
            db=self.session, current_user=self.user, request_id="req-2",
        )
        self.assertEqual(upgraded.dispatch_policy, "steer")
        self.assertEqual(upgraded.model_spec, "test:initial")
        self.assertEqual(upgraded.queue_position, 1)
        self.assertEqual(upgraded.steering_run_id, blocker.id)
        self.assertEqual(
            upgraded.request_events_url, "/api/v1/agents/sessions/thread-1/events?input_id=req-2"
        )

        # 重复升级同一条 steer 保持幂等
        same_steer = await agent_run_request_queue_service.steer_queued_request(
            db=self.session, current_user=self.user, request_id="req-2",
        )
        self.assertEqual(same_steer.request_id, "req-2")

        # 同线程已有待执行 steer，升级另一条返回 409
        with self.assertRaisesRegex(AgentRunConflictError, "已有等待执行的转向请求"):
            await agent_run_request_queue_service.steer_queued_request(
                db=self.session, current_user=self.user, request_id="req-3",
            )

        # 活跃 Run 期间禁止取消进行中的 steer
        with self.assertRaisesRegex(AgentRunConflictError, "暂时不能取消"):
            await agent_run_request_queue_service.cancel_queued_request(
                db=self.session, current_user=self.user, request_id="req-2",
            )

        # 普通排队项 req-1 可取消 + 幂等重复取消
        cancelled = await agent_run_request_queue_service.cancel_queued_request(
            db=self.session, current_user=self.user, request_id="req-1",
        )
        self.assertEqual(cancelled, {"request_id": "req-1", "status": "cancelled"})
        self.assertEqual(
            await agent_run_request_queue_service.cancel_queued_request(
                db=self.session, current_user=self.user, request_id="req-1",
            ),
            cancelled,
        )
        with self.assertRaises(AgentRunConflictError):
            await agent_run_request_queue_service.steer_queued_request(
                db=self.session, current_user=self.user, request_id="req-1",
            )

        # 阻塞 Run 完成后，dispatch_next_queued_request 优先派发 req-2 并沿用冻结模型
        blocker.agent_status = "completed"
        blocker.finished_at = datetime.now(UTC)
        agent_session = self.db.get(AgentSession, 1)
        agent_session.agent_session_metadata = {"model_spec": "test:changed"}
        self.db.commit()
        dispatched_run = await scheduler.dispatch_next_queued_request(
            "thread-1"
        )
        self.assertIsNotNone(dispatched_run)
        self.assertEqual(dispatched_run.request_id, "req-2")
        self.assertEqual(dispatched_run.run_metadata["model_spec"], "test:initial")
        self.enqueue_mock.assert_awaited_once_with(str(dispatched_run.id))

        # 已晋升的请求再调用 cancel / steer 返回带 run_id 的冲突
        with self.assertRaises(AgentRunConflictError) as cancel_conflict:
            await agent_run_request_queue_service.cancel_queued_request(
                db=self.session, current_user=self.user, request_id="req-2",
            )
        self.assertEqual(cancel_conflict.exception.run_id, dispatched_run.id)

        with self.assertRaises(AgentRunConflictError) as steer_conflict:
            await agent_run_request_queue_service.steer_queued_request(
                db=self.session, current_user=self.user, request_id="req-2",
            )
        self.assertEqual(steer_conflict.exception.run_id, dispatched_run.id)

    async def test_interrupted_cancel_pauses_queue_until_manual_continue(self):
        now = datetime.now(UTC)
        await self._add_queued(
            "req-after-int",
            content="queued after interrupt",
            queue_seq=1,
            created_at=now - timedelta(seconds=10),
        )
        interrupted = await AgentRunRepository(self.session).create_run(
            run_id="run-int",
            uid="user-1",
            agent_session_id=1,
            thread_id="thread-1",
            agent_slug="leader",
            request_id="req-int",
            trigger_message_id=None,
            agent_status="interrupted",
        )
        self.db.commit()

        snapshot = await agent_run_request_queue_service.get_thread_queue_snapshot(
            db=self.session, uid="user-1", thread_id="thread-1",
        )
        self.assertEqual(snapshot.queue.status, "interrupted")
        self.assertEqual(snapshot.queue.blocking_run_id, "run-int")
        self.assertIsNone(
            await scheduler.dispatch_next_queued_request("thread-1")
        )
        with self.assertRaisesRegex(AgentRunConflictError, "待回答的问题"):
            await agent_run_request_queue_service.steer_queued_request(
                db=self.session, current_user=self.user, request_id="req-after-int",
            )

        # 取消中断 Run 后，由于队头早于 finished_at，队列进入 paused 而非自动派发
        cancelled = await AgentRunRepository(self.session).request_cancel(interrupted.id)
        self.db.commit()
        self.assertEqual(cancelled.agent_status, "cancelled")

        paused_snapshot = await agent_run_request_queue_service.get_thread_queue_snapshot(
            db=self.session, uid="user-1", thread_id="thread-1",
        )
        self.assertEqual(paused_snapshot.queue.status, "paused")
        self.assertEqual(paused_snapshot.queue.paused_reason, "cancelled")
        self.assertTrue(paused_snapshot.queue.can_continue)

        # 自动派发跳过 paused；空闲/paused 下禁止 steer
        self.assertIsNone(
            await scheduler.dispatch_next_queued_request("thread-1")
        )
        with self.assertRaisesRegex(AgentRunConflictError, "不支持转向"):
            await agent_run_request_queue_service.steer_queued_request(
                db=self.session, current_user=self.user, request_id="req-after-int",
            )

        # 人工 continue_thread_queue 恢复派发队头
        command = dict(db=self.session, current_user=self.user, thread_id="thread-1", idempotency_key="continue")
        dispatched = await agent_run_request_queue_service.continue_thread_queue(**command)
        repeated = await agent_run_request_queue_service.continue_thread_queue(**command)
        self.assertEqual(repeated.id, dispatched.id)
        self.assertEqual(dispatched.request_id, "req-after-int")
        self.enqueue_mock.assert_awaited_once_with(str(dispatched.id))

    async def test_poison_pill_isolated_and_next_valid_request_dispatched(self):
        await self._add_queued("req-poison", queue_seq=1, model_spec="test:disabled")
        await self._add_queued("req-valid", queue_seq=2, model_spec="test:ok")
        self.db.commit()

        async def selective_model(_db, model_ref, *, category):
            if model_ref == "test:disabled":
                raise ValueError("模型 test:disabled 已停用")
            return SimpleNamespace(model_ref=model_ref, category=category)

        self.resolve_mock.side_effect = selective_model

        run = await scheduler.dispatch_next_queued_request("thread-1")
        self.assertIsNotNone(run)
        self.assertEqual(run.request_id, "req-valid")
        self.enqueue_mock.assert_awaited_once_with(str(run.id))

        self.db.expire_all()
        poison = self.db.get(AgentRunRequest, "req-poison")
        self.assertEqual(poison.status, "failed")
        self.assertIn("已停用", poison.error)
        self.assertEqual(self.db.get(Message, poison.trigger_message_id).status, "failed")

    async def test_paused_cancel_blocking_head_unlocks_newer_ready_request_and_recovery(self):
        failed_at = datetime.now(UTC)
        failed_run = await AgentRunRepository(self.session).create_run(
            run_id="run-fail-1",
            uid="user-1",
            agent_session_id=1,
            thread_id="thread-1",
            agent_slug="leader",
            request_id="req-fail-1",
            trigger_message_id=None,
            agent_status="failed",
        )
        failed_run.finished_at = failed_at
        # thread-1: 旧 steer 阻塞（paused），后跟失败后新发的请求
        await self._add_queued(
            "req-old-steer",
            thread_id="thread-1",
            agent_session_id=1,
            queue_seq=1,
            policy="steer",
            created_at=failed_at - timedelta(seconds=10),
        )
        await self._add_queued(
            "req-newer",
            thread_id="thread-1",
            agent_session_id=1,
            queue_seq=2,
            policy="enqueue",
            created_at=failed_at + timedelta(seconds=5),
        )
        # thread-2: 上一条 completed，遗留 ready 请求
        done_run = await AgentRunRepository(self.session).create_run(
            run_id="run-done-2",
            uid="user-1",
            agent_session_id=2,
            thread_id="thread-2",
            agent_slug="leader",
            request_id="req-done-2",
            trigger_message_id=None,
            agent_status="completed",
        )
        done_run.finished_at = failed_at
        await self._add_queued(
            "req-t2-ready",
            thread_id="thread-2",
            agent_session_id=2,
            queue_seq=1,
            created_at=failed_at - timedelta(seconds=2),
        )
        self.db.commit()

        # 30s 恢复扫描：只派发 thread-2 (ready)，跳过 thread-1 (paused)
        recovered = await scheduler.recover_ready_queued_requests()
        self.assertEqual(len(recovered), 1)
        self.assertEqual(self.db.get(AgentRunRequest, "req-t2-ready").status, "dispatched")
        self.assertEqual(self.db.get(AgentRunRequest, "req-old-steer").status, "queued")

        # paused 下允许取消 steer 队头，取消后新队头 req-newer (created_at > finished_at) 变为 ready 并自动派发
        cancelled = await agent_run_request_queue_service.cancel_queued_request(
            db=self.session, current_user=self.user, request_id="req-old-steer",
        )
        self.assertEqual(cancelled["status"], "cancelled")
        self.db.expire_all()
        self.assertEqual(self.db.get(AgentRunRequest, "req-newer").status, "dispatched")
        self.assertEqual(self.enqueue_mock.await_count, 2)

    async def test_stream_request_events_pushes_position_then_run_created_and_terminal(self):
        req_1 = await self._add_queued("req-sse-1", queue_seq=1)
        req_2 = await self._add_queued("req-sse-2", queue_seq=2)
        self.db.commit()

        events: list[tuple[str, dict]] = []
        stream = agent_run_request_queue_service.stream_request_events(
            request_id="req-sse-2",
            current_uid="user-1",
            poll_interval_seconds=0.0,
            heartbeat_seconds=60.0,
            max_connection_seconds=10.0,
        )

        # 第 1 帧：queued position=2
        frame_1 = await anext(stream)
        event_1, data_1 = self._parse_sse(frame_1)
        events.append((event_1, data_1))
        self.assertEqual(event_1, "queued")
        self.assertEqual(data_1["position"], 2)

        # 取消 req-1 后，第 2 帧：queued position=1
        req_1.status = "cancelled"
        self.db.commit()
        frame_2 = await anext(stream)
        event_2, data_2 = self._parse_sse(frame_2)
        self.assertEqual(event_2, "queued")
        self.assertEqual(data_2["position"], 1)

        # 派发 req-2 后，第 3 帧：run_created 并结束流
        await AgentRunRepository(self.session).create_run(
            run_id="run-sse-2",
            uid="user-1",
            agent_session_id=1,
            thread_id="thread-1",
            agent_slug="leader",
            request_id="req-sse-2",
            trigger_message_id=req_2.trigger_message_id,
            agent_status="pending",
        )
        req_2.status = "dispatched"
        req_2.dispatched_run_id = "run-sse-2"
        self.db.commit()
        frame_3 = await anext(stream)
        event_3, data_3 = self._parse_sse(frame_3)
        self.assertEqual(event_3, "run_created")
        self.assertEqual(data_3["run_id"], "run-sse-2")
        self.assertEqual(
            data_3["stream_url"], "/api/v1/agents/sessions/thread-1/events?run_id=run-sse-2"
        )
        with self.assertRaises(StopAsyncIteration):
            await anext(stream)

        # failed 终态推送 error
        req_fail = await self._add_queued("req-sse-fail", queue_seq=3)
        req_fail.status = "failed"
        req_fail.error = "模型已停用"
        self.db.commit()
        fail_frames = [
            frame
            async for frame in agent_run_request_queue_service.stream_request_events(
                request_id="req-sse-fail",
                current_uid="user-1",
                poll_interval_seconds=0.0,
            )
        ]
        self.assertEqual(len(fail_frames), 1)
        fail_event, fail_data = self._parse_sse(fail_frames[0])
        self.assertEqual(fail_event, "failed")
        self.assertEqual(fail_data["error"], "模型已停用")

    @staticmethod
    def _parse_sse(frame: str) -> tuple[str, dict]:
        event = ""
        data = "{}"
        for line in frame.splitlines():
            if line.startswith("event:"):
                event = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data = line.split(":", 1)[1].strip()
        return event, json.loads(data)
