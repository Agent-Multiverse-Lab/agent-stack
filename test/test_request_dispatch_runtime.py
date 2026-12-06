"""真实 LangGraph 轮次退出、队列路由与 Worker 恢复的回归测试。"""

import asyncio
import json
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from server.service import thread_service
from src.agents.middlewares import steer_stop_middleware as steer
from src.database.repositories.agent_run_repository import RunTerminalResult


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
        conversations = SimpleNamespace(session=db, add_message_by_thread_id=AsyncMock())
        with (
            patch.object(thread_service, "ModelMessageAuditRepository", return_value=audits),
            patch.object(thread_service, "AgentRunRepository", return_value=runs),
        ):
            result = await thread_service.save_partial_message(
                conversations,
                "t",
                uid="u",
                run_id="r",
                request_id="q",
                worker_id="w",
                full_msg=AIMessage(content="partial"),
                operation_id="model-1",
            )
        self.assertIs(result, message)
        conversations.add_message_by_thread_id.assert_not_awaited()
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
        conversations = SimpleNamespace(session=Mock(), add_message_by_thread_id=AsyncMock())
        with (
            patch.object(thread_service, "ModelMessageAuditRepository", return_value=audits),
            patch.object(thread_service, "AgentRunRepository", return_value=runs),
        ):
            result = await thread_service.save_partial_message(
                conversations,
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
        conversations.add_message_by_thread_id.assert_not_awaited()


class DispatchHTTPTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import ast
        from pathlib import Path
        from typing import Any

        from fastapi import Depends, HTTPException, status
        from fastapi.responses import JSONResponse, StreamingResponse

        from server.entities.agent import (
            AgentRunCreateRequest,
            AgentRunRequestViewResponse,
            QueuedAgentRunResponse,
            QueueStateResponse,
            RejectedAgentRunResponse,
            ThreadQueueSnapshotResponse,
        )
        from server.exception import AgentRunConflictError
        from server.service.agent_run_request_service import SubmitAgentRunRequestInput

        tree = ast.parse(Path("server/router/agent_router.py").read_text())
        target_names = {
            "create_agent_run",
            "_conflict_response",
            "list_thread_queued_requests",
            "continue_thread_queued_requests",
            "get_agent_run_request",
            "stream_agent_run_request_events",
            "cancel_queued_agent_run_request",
            "steer_queued_agent_run_request",
        }
        nodes = [
            n
            for n in tree.body
            if isinstance(n, ast.AsyncFunctionDef | ast.FunctionDef)
            and n.name in target_names
        ]
        for node in nodes:
            node.decorator_list = []
        self.module = dict(
            AgentRunCreateRequest=AgentRunCreateRequest,
            AgentRunRequestViewResponse=AgentRunRequestViewResponse,
            QueuedAgentRunResponse=QueuedAgentRunResponse,
            QueueStateResponse=QueueStateResponse,
            RejectedAgentRunResponse=RejectedAgentRunResponse,
            ThreadQueueSnapshotResponse=ThreadQueueSnapshotResponse,
            AuthenticatedUser=Any,
            AsyncSession=Any,
            Depends=Depends,
            get_db=Mock(),
            HTTPException=HTTPException,
            JSONResponse=JSONResponse,
            StreamingResponse=StreamingResponse,
            status=status,
            config=SimpleNamespace(enable_run_queue=True),
            AgentRunConflictError=AgentRunConflictError,
            agent_run_request_service=SimpleNamespace(
                SubmitAgentRunRequestInput=SubmitAgentRunRequestInput,
                submit_agent_run_request=AsyncMock(),
            ),
            agent_run_request_queue_service=SimpleNamespace(
                get_thread_queue_snapshot=AsyncMock(),
                continue_thread_queue=AsyncMock(),
                get_request_view=AsyncMock(),
                stream_request_events=Mock(),
                cancel_queued_request=AsyncMock(),
                steer_queued_request=AsyncMock(),
            ),
        )
        exec(compile(ast.Module(body=nodes, type_ignores=[]), "router", "exec"), self.module)

    async def test_dispatch_policy_defaults_queued_and_rejected_responses(self):
        from pydantic import ValidationError

        request_model = self.module["AgentRunCreateRequest"]
        queued_model = self.module["QueuedAgentRunResponse"]
        rejected_model = self.module["RejectedAgentRunResponse"]
        default_req = request_model(agent_id="a", thread_id="t")
        self.assertEqual(default_req.dispatch_policy, "enqueue")
        self.assertIsNone(default_req.model_spec)
        with self.assertRaises(ValidationError):
            request_model(agent_id="a", thread_id="t", dispatch_policy="queue")

        self.module["agent_run_request_service"].submit_agent_run_request.return_value = SimpleNamespace(
            id="run-1",
            thread_id="t",
            agent_status="pending",
            request_id="q0",
            run_metadata={"model_spec": "dashscope:qwen"},
        )
        direct_result = await self.module["create_agent_run"](
            request_model(agent_id="a", thread_id="t", model_spec="dashscope:qwen"),
            SimpleNamespace(uid="u"),
            object(),
        )
        self.assertEqual(direct_result["model_spec"], "dashscope:qwen")

        enqueue_response = queued_model(
            thread_id="t",
            dispatch_policy="enqueue",
            request_id="q1",
            model_spec="dashscope:qwen",
            queue_position=1,
            request_events_url="/api/agent/runs/requests/q1/events",
        )
        self.module["agent_run_request_service"].submit_agent_run_request.return_value = enqueue_response
        result = await self.module["create_agent_run"](default_req, SimpleNamespace(uid="u"), object())
        self.assertEqual(result.status_code, 202)
        self.assertEqual(json.loads(result.body), enqueue_response.model_dump())

        rejected_response = rejected_model(
            thread_id="t",
            request_id="q-rej",
            error="当前会话有正在执行或排队中的任务",
        )
        self.module["agent_run_request_service"].submit_agent_run_request.return_value = rejected_response
        rej = await self.module["create_agent_run"](
            request_model(agent_id="a", thread_id="t", dispatch_policy="reject"),
            SimpleNamespace(uid="u"),
            object(),
        )
        self.assertEqual(rej["status"], "rejected")
        self.assertEqual(rej["request_id"], "q-rej")
        self.assertIsNone(rej["run_id"])

    async def test_queue_snapshot_continue_request_sse_cancel_and_steer_routes(self):
        from fastapi import HTTPException

        conflict_cls = self.module["AgentRunConflictError"]
        queued_model = self.module["QueuedAgentRunResponse"]
        snapshot_model = self.module["ThreadQueueSnapshotResponse"]
        state_model = self.module["QueueStateResponse"]
        user = SimpleNamespace(uid="u")

        # 快照接口
        expected_snapshot = snapshot_model(
            requests=[],
            queue=state_model(status="paused", paused_reason="failed", blocking_run_id="r0", can_continue=True),
        )
        self.module["agent_run_request_queue_service"].get_thread_queue_snapshot.return_value = expected_snapshot
        self.assertEqual(
            await self.module["list_thread_queued_requests"]("t", user, object()),
            expected_snapshot,
        )

        # continue 接口
        self.module["agent_run_request_queue_service"].continue_thread_queue.return_value = SimpleNamespace(
            id="run-cont",
            thread_id="t",
            agent_status="pending",
            request_id="q-cont",
            run_metadata={"model_spec": "dashscope:qwen"},
        )
        continued = await self.module["continue_thread_queued_requests"]("t", user, object())
        self.assertEqual(continued["run_id"], "run-cont")
        self.assertEqual(continued["stream_url"], "/api/agent/runs/run-cont/events?thread_id=t")

        # 单条请求与 Request SSE
        self.module["agent_run_request_queue_service"].get_request_view.return_value = None
        with self.assertRaises(HTTPException) as missing_req:
            await self.module["get_agent_run_request"]("missing", user, object())
        self.assertEqual(missing_req.exception.status_code, 404)

        self.module["agent_run_request_queue_service"].get_request_view.return_value = SimpleNamespace(
            request_id="q1", status="queued"
        )
        sse_resp = await self.module["stream_agent_run_request_events"]("q1", user, object())
        self.assertEqual(sse_resp.media_type, "text/event-stream")

        # cancel & steer
        self.module["agent_run_request_queue_service"].cancel_queued_request.return_value = {
            "request_id": "q1",
            "status": "cancelled",
        }
        self.assertEqual(
            await self.module["cancel_queued_agent_run_request"]("q1", user, object()),
            {"request_id": "q1", "status": "cancelled"},
        )
        self.module["agent_run_request_queue_service"].cancel_queued_request.side_effect = conflict_cls(
            "请求已开始执行", run_id="run-9"
        )
        conflict_resp = await self.module["cancel_queued_agent_run_request"]("q1", user, object())
        self.assertEqual(conflict_resp.status_code, 409)
        self.assertEqual(json.loads(conflict_resp.body), {"detail": "请求已开始执行", "run_id": "run-9"})

        self.module["agent_run_request_queue_service"].steer_queued_request.return_value = queued_model(
            thread_id="t",
            dispatch_policy="steer",
            request_id="q1",
            model_spec="dashscope:qwen",
            queue_position=1,
            steering_run_id="run-active",
            request_events_url="/api/agent/runs/requests/q1/events",
        )
        steered = await self.module["steer_queued_agent_run_request"]("q1", user, object())
        self.assertEqual(steered.status_code, 202)
        self.assertEqual(json.loads(steered.body)["steering_run_id"], "run-active")


class WorkerDispatchAndRecoveryTest(unittest.IsolatedAsyncioTestCase):
    async def test_reconcile_and_set_run_terminal_do_not_dispatch_queue_directly(self):
        from server.worker import lease as worker_lease

        fake_repo = SimpleNamespace(
            reconcile_expired_leases=AsyncMock(
                return_value=(
                    [SimpleNamespace(id="r1", thread_id="t1", agent_status="failed")],
                    ["sub-expired"],
                )
            ),
            recover_unclaimed_pending_runs=AsyncMock(
                return_value=(
                    [SimpleNamespace(id="r-pending", thread_id="t1")],
                    [SimpleNamespace(id="r2", thread_id="t1")],
                )
            ),
            set_agent_terminal=AsyncMock(
                return_value=RunTerminalResult(
                    run=SimpleNamespace(id="r1", thread_id="t1", agent_status="completed"),
                    changed=True,
                    cascaded_signal_run_ids=["sub-terminal"],
                )
            ),
        )
        with (
            patch.object(worker_lease.postgres_manager, "get_async_session_context", fake_session),
            patch.object(worker_lease, "AgentRunRepository", return_value=fake_repo),
            patch(
                "server.service.agent_run_request_queue_service.dispatch_next_queued_request",
                AsyncMock(),
            ) as dispatch_mock,
            patch.object(worker_lease, "enqueue_agent_run", AsyncMock()) as enqueue_mock,
            patch.object(
                worker_lease, "publish_agent_run_cancel_signal", AsyncMock()
            ) as signal_mock,
        ):
            reconciled_count = await worker_lease.reconcile_expired_run_leases()
            self.assertEqual(1, reconciled_count)
            enqueue_mock.assert_not_awaited()
            signal_mock.assert_awaited_once_with("sub-expired")
            dispatch_mock.assert_not_awaited()

            signal_mock.reset_mock()
            timed_out_count = await worker_lease.recover_unclaimed_pending_runs()
            self.assertEqual(1, timed_out_count)
            enqueue_mock.assert_awaited_once_with("r-pending")
            signal_mock.assert_not_awaited()
            dispatch_mock.assert_not_awaited()

            signal_mock.reset_mock()
            await worker_lease.set_run_terminal("r1", status="completed", worker_id="w1")
            signal_mock.assert_awaited_once_with("sub-terminal")
            dispatch_mock.assert_not_awaited()

    async def test_lease_reaper_runs_ready_queue_recovery(self):
        from server.worker import lifespan as worker_lifespan

        sleep_calls = 0

        async def fake_sleep(_seconds):
            nonlocal sleep_calls
            sleep_calls += 1
            if sleep_calls > 1:
                raise asyncio.CancelledError

        reconcile_mock = AsyncMock()
        recover_pending_mock = AsyncMock()
        recover_ready_mock = AsyncMock()
        calls = Mock()
        calls.attach_mock(reconcile_mock, "reconcile")
        calls.attach_mock(recover_pending_mock, "recover_pending")
        calls.attach_mock(recover_ready_mock, "recover_ready")
        with (
            patch.object(worker_lifespan.asyncio, "sleep", side_effect=fake_sleep),
            patch.object(worker_lifespan, "reconcile_expired_run_leases", reconcile_mock),
            patch.object(worker_lifespan, "recover_unclaimed_pending_runs", recover_pending_mock),
            patch.object(worker_lifespan, "recover_ready_queued_requests", recover_ready_mock),
        ):
            with self.assertRaises(asyncio.CancelledError):
                await worker_lifespan._run_lease_reaper()
        self.assertEqual(
            [call.reconcile(), call.recover_pending(), call.recover_ready()],
            calls.mock_calls,
        )

    async def test_worker_startup_reconciles_only_expired_leases(self):
        from server.worker import lifespan as worker_lifespan

        stop_reaper = asyncio.Event()

        async def fake_reaper():
            await stop_reaper.wait()

        reconcile_mock = AsyncMock()
        recover_pending_mock = AsyncMock()
        recover_ready_mock = AsyncMock()
        calls = Mock()
        calls.attach_mock(reconcile_mock, "reconcile")
        calls.attach_mock(recover_pending_mock, "recover_pending")
        calls.attach_mock(recover_ready_mock, "recover_ready")
        ctx: dict = {}

        with (
            patch.object(worker_lifespan, "init_sandbox_provider"),
            patch.object(worker_lifespan.postgres_manager, "initialize", AsyncMock()),
            patch.object(worker_lifespan.postgres_manager, "ensure_tables_exist", AsyncMock()),
            patch.object(worker_lifespan.postgres_manager, "setup_langgraph_persistence", AsyncMock()),
            patch.object(worker_lifespan, "ensure_agents_exist", AsyncMock()),
            patch.object(worker_lifespan, "reconcile_expired_run_leases", reconcile_mock),
            patch.object(worker_lifespan, "recover_unclaimed_pending_runs", recover_pending_mock),
            patch.object(worker_lifespan, "recover_ready_queued_requests", recover_ready_mock),
            patch.object(worker_lifespan, "_run_lease_reaper", side_effect=fake_reaper),
        ):
            try:
                await worker_lifespan.worker_startup(ctx)
                reaper_task = ctx.get(worker_lifespan.LEASE_REAPER_CTX_KEY)
                self.assertIsInstance(reaper_task, asyncio.Task)
            finally:
                stop_reaper.set()
                reaper_task = ctx.get(worker_lifespan.LEASE_REAPER_CTX_KEY)
                if isinstance(reaper_task, asyncio.Task):
                    reaper_task.cancel()
                    await asyncio.gather(reaper_task, return_exceptions=True)

        self.assertEqual(
            [call.reconcile(), call.recover_pending(), call.recover_ready()],
            calls.mock_calls,
        )

    async def test_process_agent_run_dispatch_on_completed_and_redelivery(self):
        from server.worker.jobs import agent_run as worker_job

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
