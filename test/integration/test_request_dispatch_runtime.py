"""真实 LangGraph 轮次退出、队列路由与 Worker 恢复的回归测试。"""

import asyncio
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from backend.agents.middlewares import steer_stop_middleware as steer
from backend.agents.repositories.agent_run_repository import RunTerminalResult
from backend.agents.schemas import QueuedAgentRunResponse, QueueStateResponse, RejectedAgentRunResponse, ThreadQueueSnapshotResponse
from backend.agents.services import checkpoint_messages as thread_service


@asynccontextmanager
async def fake_session():
    yield object()


class ToolModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


class SteerBoundaryTest(unittest.IsolatedAsyncioTestCase):
    async def test_tools_finish_before_stop_and_checkpoint_preserves_pairs(self):
        executed = []
        queued = False

        @tool
        async def finish_work() -> str:
            """完成当前工具。"""
            nonlocal queued
            executed.append("tool")
            queued = True
            return "done"

        async def should_stop(_run_id):
            executed.append("steer_check")
            return queued

        model = ToolModel(
            messages=iter(
                [
                    AIMessage(
                        content="working",
                        tool_calls=[{"name": "finish_work", "args": {}, "id": "call-1"}],
                    ),
                    AIMessage(content="should not execute"),
                ]
            )
        )
        graph = create_agent(
            model,
            tools=[finish_work],
            middleware=[steer.SteerStopMiddleware()],
            checkpointer=InMemorySaver(),
        )
        config = {"configurable": {"thread_id": "thread-1"}}
        with patch.object(steer, "should_stop_for_steer", side_effect=should_stop):
            result = await graph.ainvoke(
                {"messages": [HumanMessage(content="go")]},
                config,
                context=SimpleNamespace(thread_id="thread-1", run_id="run-1"),
            )
        self.assertEqual(executed, ["steer_check", "tool", "steer_check"])
        self.assertEqual([m.type for m in result["messages"]], ["human", "ai", "tool"])
        checkpoint = await graph.aget_state(config)
        self.assertEqual(checkpoint.values["messages"][-1].tool_call_id, "call-1")

    async def test_after_model_catches_no_tool_turn_and_skips_tool_turn(self):
        middleware = steer.SteerStopMiddleware()
        runtime = SimpleNamespace(context=SimpleNamespace(thread_id="t", run_id="run-1"))
        with patch.object(steer, "should_stop_for_steer", AsyncMock(return_value=True)) as check_mock:
            # 带 tool_calls 时不跳过工具批次
            tool_state = {
                "messages": [
                    AIMessage(content="", tool_calls=[{"name": "f", "args": {}, "id": "c1"}])
                ]
            }
            self.assertIsNone(await middleware.aafter_model(tool_state, runtime))
            check_mock.assert_not_awaited()

            # 无 tool_calls 时兜底退出
            plain_state = {"messages": [AIMessage(content="done")]}
            self.assertEqual(
                await middleware.aafter_model(plain_state, runtime),
                {"jump_to": "end"},
            )
            check_mock.assert_awaited_once_with("run-1")

    async def test_should_stop_for_steer_requires_running_chat_run(self):
        run_repo = SimpleNamespace(get_run=AsyncMock())
        queue_repo = SimpleNamespace(has_queued_steer_for_thread=AsyncMock(return_value=True))
        with (
            patch.object(steer, "session_context", fake_session),
            patch.object(steer, "AgentRunRepository", return_value=run_repo),
            patch.object(steer, "AgentRunRequestQueueRepository", return_value=queue_repo),
        ):
            run_repo.get_run.return_value = SimpleNamespace(
                thread_id="t1", agent_status="running", run_type="resume"
            )
            self.assertFalse(await steer.should_stop_for_steer("run-resume"))

            run_repo.get_run.return_value = SimpleNamespace(
                thread_id="t1", agent_status="cancel_requested", run_type="chat"
            )
            self.assertFalse(await steer.should_stop_for_steer("run-cancelling"))

            run_repo.get_run.return_value = SimpleNamespace(
                thread_id="t1", agent_status="running", run_type="chat"
            )
            self.assertTrue(await steer.should_stop_for_steer("run-chat"))


class PartialReconciliationTest(unittest.IsolatedAsyncioTestCase):
    async def test_partial_reuses_audit_and_keeps_output_binding(self):
        message = SimpleNamespace(id=7, message_type="model_audit")
        audits = SimpleNamespace(
            get=AsyncMock(return_value=message),
            reconcile_to_history=AsyncMock(return_value=message),
        )
        runs = SimpleNamespace(
            lock_output_persistence=AsyncMock(return_value=object()),
            set_output_message=AsyncMock(),
        )
        db = SimpleNamespace(commit=AsyncMock(), rollback=AsyncMock())
        agent_sessions = SimpleNamespace(session=db, add_message_by_thread_id=AsyncMock())
        with (
            patch.object(thread_service, "ModelMessageAuditRepository", return_value=audits),
            patch.object(thread_service, "AgentRunRepository", return_value=runs),
        ):
            result = await thread_service.save_partial_message(
                agent_sessions,
                "t",
                uid="u",
                run_id="r",
                request_id="q",
                worker_id="w",
                full_msg=AIMessage(content="partial"),
                operation_id="model-1",
            )
        self.assertIs(result, message)
        agent_sessions.add_message_by_thread_id.assert_not_awaited()
        self.assertEqual(audits.reconcile_to_history.await_args.kwargs["content"], "partial")
        runs.set_output_message.assert_awaited_once_with(
            run_id="r", output_message_id=7, worker_id="w"
        )

    async def test_checkpoint_message_is_not_overwritten_or_duplicated(self):
        message = SimpleNamespace(id=7, message_type="text", content="complete")
        audits = SimpleNamespace(
            get=AsyncMock(return_value=message),
            reconcile_to_history=AsyncMock(),
        )
        runs = SimpleNamespace(lock_output_persistence=AsyncMock(return_value=object()))
        agent_sessions = SimpleNamespace(session=Mock(), add_message_by_thread_id=AsyncMock())
        with (
            patch.object(thread_service, "ModelMessageAuditRepository", return_value=audits),
            patch.object(thread_service, "AgentRunRepository", return_value=runs),
        ):
            result = await thread_service.save_partial_message(
                agent_sessions,
                "t",
                uid="u",
                run_id="r",
                request_id="q",
                worker_id="w",
                full_msg=AIMessage(content="partial"),
                operation_id="model-1",
            )
        self.assertIs(result, message)
        audits.reconcile_to_history.assert_not_awaited()
        agent_sessions.add_message_by_thread_id.assert_not_awaited()

class DispatchHTTPTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import httpx
        from fastapi import FastAPI

        from backend.api.dependencies.auth import get_current_user
        from backend.api.router.public_v1.agents import controllers, events, public_agents_router
        from backend.database import get_db

        self.enterContext(patch.object(events, "config", SimpleNamespace(enable_run_queue=True)))
        self.submit = self.enterContext(patch.object(controllers.request_service, "submit_agent_run_request", AsyncMock()))
        self.queue = SimpleNamespace(
            get_thread_queue_snapshot=AsyncMock(), continue_thread_queue=AsyncMock(), get_request_view=AsyncMock(),
            stream_request_events=Mock(), cancel_queued_request=AsyncMock(), steer_queued_request=AsyncMock(),
        )
        for method, mock in vars(self.queue).items():
            self.enterContext(patch.object(controllers.queue, method, mock))
        self.enterContext(patch.object(controllers.SessionController, "require_session", AsyncMock(
            return_value=SimpleNamespace(agent_id="a", id=1),
        )))
        self.enterContext(patch.object(controllers.SessionController, "receipt", AsyncMock(
            return_value={"event_id": "event", "session_id": "t"},
        )))
        app = FastAPI()
        app.include_router(public_agents_router)
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(uid="u", id=1)
        app.dependency_overrides[get_db] = lambda: SimpleNamespace(close=AsyncMock())
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test/v1/agents/sessions/t/",
        ))
        self.message = {"type": "agent.session.input.message", "input": [
            {"role": "user", "content": [{"type": "input_text", "text": "hello"}]},
        ]}

    async def post(self, event, key="key"):
        return await self.client.post("events", headers={"Idempotency-Key": key}, json={"events": [event]})

    async def test_idempotency_header_reaches_input_service(self):
        self.submit.return_value = QueuedAgentRunResponse(thread_id="t", dispatch_policy="enqueue", request_id="q1")
        for key, expected in [("key", 202), (" ", 422), ("x" * 129, 422)]:
            response = await self.post(self.message, key)
            self.assertEqual(response.status_code, expected, response.text)
        for data in ([], [self.message], [self.message, self.message]):
            request = await self.client.post("events", json={"events": data}, headers={} if len(data) == 1 else {"Idempotency-Key": "key"})
            self.assertEqual(request.status_code, 422)
        self.submit.assert_awaited_once()
        request = self.submit.await_args.kwargs["request_input"]
        self.assertEqual((request.agent_id, request.thread_id, request.idempotency_key), ("a", "t", "key"))
        self.assertEqual(request.dispatch_policy, "enqueue")
        self.assertIsNone(request.model_spec)

    async def test_dispatch_policy_defaults_queued_and_rejected_responses(self):
        self.assertEqual(422, (await self.post({**self.message, "options": {"mode": "queue"}})).status_code)
        self.assertEqual(422, (await self.post({**self.message, "agent_id": "untrusted"})).status_code)
        self.submit.return_value = SimpleNamespace(
            id="run-1", thread_id="t", turn_id="one", agent_status="pending", request_id="q0",
            run_metadata={"model_spec": "dashscope:qwen"},
        )
        response = await self.post({**self.message, "options": {"model": "dashscope:qwen"}})
        self.assertEqual(response.json()["model_spec"], "dashscope:qwen")
        self.assertEqual(self.submit.await_args.kwargs["request_input"].model_spec, "dashscope:qwen")
        self.submit.return_value = QueuedAgentRunResponse(thread_id="t", request_id="q1", dispatch_policy="enqueue")
        self.assertEqual((await self.post(self.message)).json()["status"], "queued")
        self.submit.return_value = RejectedAgentRunResponse(thread_id="t", request_id="q2", error="busy")
        rejected = (await self.post({**self.message, "options": {"mode": "reject"}})).json()
        self.assertEqual((rejected["status"], rejected["request_id"], rejected["run_id"]), ("rejected", "q2", None))

    async def test_queue_snapshot_continue_request_sse_cancel_and_steer_routes(self):
        from backend.exception import AgentRunConflictError

        self.queue.get_thread_queue_snapshot.return_value = ThreadQueueSnapshotResponse(
            requests=[], queue=QueueStateResponse(status="paused", paused_reason="failed", blocking_run_id="r0", can_continue=True),
        )
        self.assertTrue((await self.client.get("queue")).json()["queue"]["can_continue"])
        self.queue.continue_thread_queue.return_value = SimpleNamespace(
            id="next", thread_id="t", turn_id="turn", agent_status="pending", request_id="q1", run_metadata={"model_spec": "a:b"},
        )
        result = await self.post({"type": "agent.session.input.continue"})
        self.assertEqual(result.json()["stream_url"], "/api/v1/agents/sessions/t/events?run_id=next")
        cancel = {"type": "agent.session.input.cancel_input", "input_id": "q1"}
        for item in [None, SimpleNamespace(thread_id="another")]:
            self.queue.get_request_view.return_value = item
            self.assertEqual(404, (await self.client.get("inputs/q1")).status_code)
            self.assertEqual(404, (await self.client.get("events?input_id=q1")).status_code)
            self.assertEqual(404, (await self.post(cancel)).status_code)
        self.queue.cancel_queued_request.assert_not_awaited()
        self.queue.get_request_view.return_value = SimpleNamespace(thread_id="t")
        self.queue.stream_request_events.return_value = iter(["event: queued\ndata: {}\n\n"])
        sse = await self.client.get("events?input_id=q1")
        self.assertIn("text/event-stream", sse.headers["content-type"])
        self.assertIn("event: queued", sse.text)
        self.queue.cancel_queued_request.return_value = {"request_id": "q1", "status": "cancelled"}
        self.assertEqual((await self.post(cancel)).json()["status"], "cancelled")
        self.queue.cancel_queued_request.side_effect = AgentRunConflictError("已开始", run_id="run-9")
        conflict = await self.post(cancel)
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json(), {"detail": "已开始", "run_id": "run-9"})
        self.queue.steer_queued_request.return_value = QueuedAgentRunResponse(
            thread_id="t", dispatch_policy="steer", request_id="q1", steering_run_id="active",
        )
        steered = await self.post({"type": "agent.session.input.promote", "input_id": "q1"})
        self.assertEqual(steered.status_code, 202)
        self.assertEqual(steered.json()["steering_run_id"], "active")

    async def test_session_stream_scopes_ids_and_resets_offset_on_new_run(self):
        from backend.api.router.public_v1.agents import subscriptions

        async def frames(**kwargs):
            yield "id: 52-1\nevent: end\ndata: {}\n\n"

        sessions = Mock()
        sessions.get_top_level_for_user = AsyncMock(side_effect=[SimpleNamespace(id=1), SimpleNamespace(id=1), LookupError()])
        turns = Mock()
        turns.list_current_views = AsyncMock(side_effect=[
            {1: (None, SimpleNamespace(id=run_id), None)} for run_id in ("first", "second")
        ])
        with (
            patch.object(subscriptions, "session_context", fake_session),
            patch.object(subscriptions, "AgentSessionRepository", return_value=sessions),
            patch.object(subscriptions, "AgentTurnRepository", return_value=turns),
            patch.object(subscriptions, "stream_agent_run_events", side_effect=frames) as stream,
        ):
            events = [frame async for frame in subscriptions.session_events("u", "s", "first", "42-7")]
        self.assertEqual([frame.splitlines()[0] for frame in events], ["id: first:52-1", "id: second:52-1"])
        self.assertEqual([c.kwargs["after_id"] for c in stream.call_args_list], ["42-7", "0-0"])

    async def test_stream_resumes_at_scoped_offset(self):
        from backend.api.router.public_v1.agents import controllers, events

        with patch.object(controllers.SessionController, "require_run", AsyncMock()), patch.object(
            events.run_service, "stream_agent_run_events", Mock(return_value=iter(["event: end\ndata: {}\n\n"])),
        ) as stream:
            response = await self.client.get("events?run_id=r", headers={"Last-Event-ID": "r:42-7"})
            self.assertEqual(response.status_code, 200)
            stream.assert_called_once_with(run_id="r", current_uid="u", thread_id="t", after_id="42-7")
            for cursor in ("other:42-7", "not-a-cursor"):
                response = await self.client.get("events?run_id=r", headers={"Last-Event-ID": cursor})
                self.assertEqual(response.status_code, 400)


class WorkerDispatchAndRecoveryTest(unittest.IsolatedAsyncioTestCase):
    async def test_direct_suspension_wakes_a_deferred_member_with_a_new_job_key(self):
        from backend.worker import lease

        repo = SimpleNamespace(suspend_for_turns=AsyncMock(return_value=SimpleNamespace(turn_id="turn")))
        deferred = SimpleNamespace(id="child", run_metadata={"cooperation_deferred_at": "waiting-since"})
        with (
            patch.object(lease.postgres_manager, "get_async_session_context", fake_session),
            patch.object(lease, "AgentRunRepository", return_value=repo),
            patch.object(lease, "enqueue_sandbox_release", AsyncMock()),
            patch.object(lease, "deferred_member", AsyncMock(return_value=deferred)),
            patch.object(lease, "recover_cooperation_waits", AsyncMock()) as recover,
            patch.object(lease, "enqueue_agent_run", AsyncMock()) as enqueue,
        ):
            await lease.suspend_for_turns("parent", "owner", [{"turn_ids": ["child-turn"]}])
        recover.assert_awaited_once_with(waiting_turn_id="turn")
        enqueue.assert_awaited_once_with("child", wake_token="slot:waiting-since")

    async def test_failed_reconciliation_and_lost_notification_do_not_block_other_runs(self):
        from backend.worker import lease

        repo = SimpleNamespace(
            expired_lease_candidates=AsyncMock(return_value=["bad", "expired", "renewed", "cancelled"]),
            reconcile_expired_lease=AsyncMock(side_effect=[
                ValueError("invalid state"), SimpleNamespace(agent_status="failed", turn_id="first"),
                None, SimpleNamespace(agent_status="cancelled", turn_id="last"),
            ]),
        )
        factory = Mock(side_effect=fake_session)
        with (
            patch.object(lease.postgres_manager, "get_async_session_context", factory),
            patch.object(lease, "AgentRunRepository", return_value=repo),
            patch.object(lease, "notify_run_terminal", AsyncMock(side_effect=[ConnectionError(), None])) as notify,
        ):
            with self.assertRaisesRegex(RuntimeError, "失败 2 条"):
                await lease.reconcile_expired_run_leases()
        self.assertEqual(factory.call_count, 5)
        self.assertEqual(notify.await_args_list, [
            call("expired", "failed", "first"), call("cancelled", "cancelled", "last"),
        ])

    async def test_pending_recovery_continues_after_an_unavailable_job(self):
        from backend.worker import lease

        repo = SimpleNamespace(recover_unclaimed_pending_runs=AsyncMock(return_value=[
            SimpleNamespace(id="first"), SimpleNamespace(id="second"),
        ]))
        with (
            patch.object(lease.postgres_manager, "get_async_session_context", fake_session),
            patch.object(lease, "AgentRunRepository", return_value=repo),
            patch.object(lease, "enqueue_agent_run", AsyncMock(side_effect=[ConnectionError(), None])) as enqueue,
        ):
            with self.assertRaisesRegex(RuntimeError, "补投失败 1 条"):
                await lease.recover_unclaimed_pending_runs()
        self.assertEqual(enqueue.await_args_list, [call("first"), call("second")])

    async def test_reconcile_and_set_run_terminal_do_not_dispatch_queue_directly(self):
        from backend.worker import lease as worker_lease

        fake_repo = SimpleNamespace(
            expired_lease_candidates=AsyncMock(return_value=["r1"]),
            reconcile_expired_lease=AsyncMock(
                return_value=SimpleNamespace(id="r1", thread_id="t1", agent_status="failed", turn_id=None)
            ),
            recover_unclaimed_pending_runs=AsyncMock(
                return_value=[SimpleNamespace(id="r-pending", thread_id="t1")]
            ),
            set_agent_terminal=AsyncMock(
                return_value=RunTerminalResult(
                    run=SimpleNamespace(id="r1", thread_id="t1", agent_status="completed"),
                    changed=True,
                )
            ),
        )
        with (
            patch.object(worker_lease.postgres_manager, "get_async_session_context", fake_session),
            patch.object(worker_lease, "AgentRunRepository", return_value=fake_repo),
            patch.object(worker_lease, "recover_cooperation_waits", AsyncMock()) as recover_waits,
            patch.object(worker_lease, "enqueue_sandbox_release", AsyncMock()) as cleanup,
            patch(
                "backend.agents.services.scheduler.dispatch_next_queued_request",
                AsyncMock(),
            ) as dispatch_mock,
            patch.object(worker_lease, "enqueue_agent_run", AsyncMock()) as enqueue_mock,
            patch.object(worker_lease, "deferred_member", AsyncMock(return_value=None)) as deferred,
        ):
            reconciled_count = await worker_lease.reconcile_expired_run_leases()
            self.assertEqual(1, reconciled_count)
            enqueue_mock.assert_not_awaited()
            deferred.assert_awaited_once()
            deferred.reset_mock()
            dispatch_mock.assert_not_awaited()

            cleanup.assert_awaited_once_with("r1")
            published_count = await worker_lease.recover_unclaimed_pending_runs()
            recover_waits.assert_not_awaited()
            self.assertEqual(1, published_count)
            enqueue_mock.assert_awaited_once_with("r-pending")
            dispatch_mock.assert_not_awaited()

            await worker_lease.set_run_terminal("r1", status="completed", worker_id="w1")
            deferred.assert_awaited_once()
            dispatch_mock.assert_not_awaited()

    async def test_lease_reaper_runs_the_same_recovery_as_startup(self):
        from backend.worker import lifespan as worker_lifespan

        redis = AsyncMock()
        ctx = {"redis": redis}
        for name in ("initialize", "ensure_tables_exist", "setup_langgraph_persistence", "dispose"):
            self.enterContext(patch.object(worker_lifespan.postgres_manager, name, AsyncMock()))
        self.enterContext(patch.object(worker_lifespan, "ensure_agents_exist", AsyncMock()))
        self.enterContext(patch.object(worker_lifespan.config, "enable_run_queue", False))
        calls = self.enterContext(patch.object(worker_lifespan, "reconcile_once", AsyncMock()))
        with patch.object(worker_lifespan.asyncio, "sleep", side_effect=[None, asyncio.CancelledError]):
            await worker_lifespan.worker_startup(ctx)
            with self.assertRaises(asyncio.CancelledError):
                await ctx[worker_lifespan.LEASE_REAPER_CTX_KEY]
            await worker_lifespan.worker_shutdown(ctx)
        self.assertEqual(calls.await_args_list, [call(redis), call(redis)])

    async def test_reconciliation_continues_after_a_failed_phase_but_does_not_renew_health(self):
        from backend.worker import lifespan as worker_lifespan

        redis = AsyncMock()
        phases = [
            "reconcile_expired_run_leases", "reconcile_pending_runtime_cleanups", "reconcile_stopped_trees",
            "reconcile_checkpoints", "recover_cooperation_waits", "recover_unclaimed_pending_runs",
            "recover_ready_queued_requests", "recover_scheduled_dispatches", "claim_and_dispatch_due_jobs",
        ]
        self.enterContext(patch.object(worker_lifespan.config, "enable_run_queue", True))
        tracker = Mock()
        for phase in phases:
            callback = self.enterContext(patch.object(worker_lifespan, phase, AsyncMock()))
            tracker.attach_mock(callback, phase)
        tracker.reconcile_pending_runtime_cleanups.side_effect = RuntimeError("sandbox offline")
        self.assertFalse(await worker_lifespan.reconcile_once(redis))
        self.assertEqual(tracker.mock_calls, [getattr(call, name)() for name in phases])
        redis.set.assert_not_awaited()
        tracker.reconcile_pending_runtime_cleanups.side_effect = None
        self.assertTrue(await worker_lifespan.reconcile_once(redis))
        redis.set.assert_awaited_once_with(worker_lifespan.health_key(), "ok", ex=90)
        tracker.reconcile_expired_run_leases.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await worker_lifespan.reconcile_once(redis)
        self.assertEqual(redis.set.await_count, 1)

    async def test_process_agent_run_dispatch_on_completed_and_redelivery(self):
        from backend.worker.jobs import agent_run as worker_job

        async def run_case(
            *,
            initial_status="pending",
            chunks=None,
            stream_error=None,
            final_status="completed",
            changed=True,
            cancelled=False,
            dispatch_side_effect=None,
        ):
            run = SimpleNamespace(
                id="run-1",
                agent_status=initial_status,
                uid="u1",
                agent_id="leader",
                thread_id="thread-1",
                request_id="req-1",
                run_type="chat",
                trigger_message_id=1,
                created_by_run_id=None,
                run_metadata={},
            )
            controller = SimpleNamespace(
                start=Mock(),
                close=AsyncMock(),
                is_cancelled=AsyncMock(return_value=cancelled),
                lease_lost=False,
            )

            async def fake_stream(**_kwargs):
                if stream_error is not None:
                    raise stream_error
                for item in (chunks or []):
                    yield item

            async def passthrough(iterator, **_kwargs):
                async for item in iterator:
                    yield item

            dispatch_mock = AsyncMock(side_effect=dispatch_side_effect)
            with (
                patch.object(worker_job, "_get_agent_run", AsyncMock(return_value=run)),
                patch.object(
                    worker_job,
                    "_get_agent_input_msg",
                    AsyncMock(
                        return_value=SimpleNamespace(
                            content="hi",
                            message_type="text",
                            image_content=None,
                            msg_metadata={},
                        )
                    ),
                ),
                patch.object(worker_job, "_get_user", AsyncMock(return_value=SimpleNamespace(uid="u1"))),
                patch.object(worker_job, "build_agent_input_msg", Mock(return_value="input")),
                patch.object(worker_job, "set_run_running", AsyncMock(return_value=run)),
                patch.object(worker_job, "AgentRunController", return_value=controller),
                patch.object(
                    worker_job,
                    "StreamEventSmoother",
                    return_value=SimpleNamespace(append=AsyncMock(), release=AsyncMock()),
                ),
                patch.object(
                    worker_job, "stream_agent_response", side_effect=lambda **kwargs: fake_stream(**kwargs)
                ),
                patch.object(worker_job, "cancellable_stream", new=passthrough),
                patch.object(worker_job, "normalize_stream_agent_chunk", side_effect=lambda c: [c]),
                patch.object(worker_job, "resolve_thread_id", side_effect=lambda _c, tid: tid),
                patch.object(worker_job, "write_stream_event", AsyncMock()),
                patch.object(worker_job, "write_end_stream_event", AsyncMock()),
                patch.object(
                    worker_job, "finalize_run", AsyncMock(return_value=(final_status, changed))
                ) as finalize_mock,
                patch.object(worker_job, "dispatch_next_queued_request", dispatch_mock),
            ):
                await worker_job.process_agent_run({"worker_id": "w1"}, "run-1")
            return dispatch_mock, finalize_mock

        # 1. 自然 completed（含安全点 steer 让位后结束）-> 写 completed 并触发派发
        dispatch_mock, finalize_mock = await run_case(
            chunks=[{"status": "finished"}], final_status="completed", changed=True
        )
        self.assertEqual(finalize_mock.await_args.kwargs["status"], "completed")
        dispatch_mock.assert_awaited_once_with("thread-1")

        # 2. 已 completed 的重复投递也会补调派发
        dispatch_mock, finalize_mock = await run_case(initial_status="completed")
        finalize_mock.assert_not_awaited()
        dispatch_mock.assert_awaited_once_with("thread-1")

        # 3. dispatch_next_queued_request 抛异常不回退已完成 Run
        dispatch_mock, finalize_mock = await run_case(
            chunks=[{"status": "finished"}],
            final_status="completed",
            changed=True,
            dispatch_side_effect=RuntimeError("db temporary glitch"),
        )
        dispatch_mock.assert_awaited_once_with("thread-1")
        self.assertEqual(finalize_mock.await_count, 1)

        # 4. 不触发派发的场景: changed=False / 手动取消 / interrupted / error / 已 failed 重复投递
        for kwargs in (
            dict(chunks=[{"status": "finished"}], final_status="completed", changed=False),
            dict(
                stream_error=asyncio.CancelledError(),
                final_status="cancelled",
                changed=True,
                cancelled=True,
            ),
            dict(
                chunks=[{"status": "ask_human", "pending_interrupt": {"name": "ask_user"}}],
                final_status="interrupted",
                changed=True,
            ),
            dict(chunks=[{"status": "error", "error": "boom"}], final_status="failed", changed=True),
            dict(initial_status="failed"),
        ):
            dispatch_mock, _ = await run_case(**kwargs)
            dispatch_mock.assert_not_awaited()
