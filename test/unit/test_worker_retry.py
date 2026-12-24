"""隔离外部服务，验证 Worker 重试与 SQL 终态边界。"""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, Mock, patch

from arq.worker import RetryJob
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy.exc import DisconnectionError, OperationalError

from backend.agents.services.run_lifecycle import TurnSettlement
from backend.worker.app import ARQ_JOB_TIMEOUT_SECONDS, WorkerSettings
from backend.worker.jobs import agent_run


class WorkerRetryTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.run = SimpleNamespace(
            id="run-1", agent_status="queued", uid="user-1", agent_id="leader",
            thread_id="thread-1", request_id="request-1", run_type="chat",
            trigger_message_id=1, created_by_run_id=None, run_metadata={},
        )
        self.controller = SimpleNamespace(
            start=Mock(), close=AsyncMock(), is_cancelled=AsyncMock(return_value=False),
        )
        self.chunks = [{"status": "finished"}]
        self.stream_error = None

        async def stream(**kwargs):
            if self.stream_error is not None:
                raise self.stream_error
            for chunk in self.chunks:
                yield chunk

        async def cancellable_stream(iterator, **kwargs):
            async for chunk in iterator:
                yield chunk

        async def finalize(run_id, *, status, **kwargs):
            self.run.agent_status = status
            return status, True

        self.namespace = {
            "dispatch_next_queued_request": AsyncMock(),
            "notify_run_terminal": AsyncMock(),
            "_get_agent_run": AsyncMock(return_value=self.run),
            "_get_agent_input_msg": AsyncMock(return_value=SimpleNamespace(content="hello", message_type="human", image_content=None, msg_metadata={})),
            "_get_user": AsyncMock(return_value=SimpleNamespace(uid="user-1")),
            "build_agent_input_msg": Mock(return_value="input"),
            "set_run_running": AsyncMock(return_value=self.run),
            "release_run_for_retry": AsyncMock(return_value=True),
            "set_run_terminal": AsyncMock(return_value=("failed", True)),
            "clear_agent_run_cancel_signal": AsyncMock(),
            "write_stream_event": AsyncMock(), "write_end_stream_event": AsyncMock(),
            "AgentRunController": Mock(return_value=self.controller),
            "StreamEventSmoother": Mock(return_value=SimpleNamespace(release=AsyncMock(), append=AsyncMock())),
            "stream_agent_response": stream, "resume_agent_response": stream,
            "cancellable_stream": cancellable_stream,
            "normalize_stream_agent_chunk": lambda chunk: [chunk],
            "resolve_thread_id": lambda chunk, thread_id: thread_id,
            "map_stream_event": Mock(return_value=("status", {})),
            "finalize_run": AsyncMock(side_effect=finalize),
        }
        self.enterContext(patch.multiple(agent_run, **self.namespace))
        self.process = agent_run.process_agent_run
        self.retryable_error = agent_run.RetryableWorkerError

    async def test_preparation_retryable_errors_raise_retry_job_without_terminal(self):
        errors = [
            RetryJob("retryable"),
            self.retryable_error("retryable"),
        ]
        for job_try in (1, 2):
            for error in errors:
                with self.subTest(job_try=job_try, error=type(error).__name__):
                    self.namespace["_get_agent_run"].side_effect = error
                    with self.assertRaises(RetryJob) as raised:
                        await self.process({"worker_id": "worker-test", "job_try": job_try}, "run-1")
                    self.assertIs(raised.exception, error)
        self.namespace["set_run_terminal"].assert_not_awaited()
        self.namespace["write_stream_event"].assert_not_awaited()
        self.namespace["finalize_run"].assert_not_awaited()

    async def test_ordinary_preparation_errors_fail_without_retry(self):
        class ApplicationError(Exception):
            pass

        errors = [
            Exception("error"), ApplicationError("error"), ValueError("invalid"),
        ]
        for job_try in (1, 3):
            for error in errors:
                with self.subTest(job_try=job_try, error=type(error).__name__):
                    self.namespace["set_run_terminal"].reset_mock()
                    self.namespace["_get_user"].side_effect = error
                    with self.assertRaises(type(error)) as raised:
                        await self.process({"worker_id": "worker-test", "job_try": job_try}, "run-1")
                    self.assertIs(raised.exception, error)
                    self.assertNotIsInstance(raised.exception, RetryJob)
                    self.namespace["set_run_terminal"].assert_awaited_once_with(
                        "run-1", worker_id=ANY, status="failed", error=str(error), error_type=type(error).__name__,
                    )
        self.namespace["finalize_run"].assert_not_awaited()

    async def test_retry_reloads_run_and_executes_agent_once_after_recovery(self):
        self.namespace["_get_agent_run"].side_effect = [self.retryable_error("retryable"), self.run]
        with self.assertRaises(RetryJob):
            await self.process({"worker_id": "worker-test", "job_try": 1}, "run-1")
        await self.process({"worker_id": "worker-test", "job_try": 2}, "run-1")
        self.assertEqual(self.namespace["_get_agent_run"].await_count, 2)
        self.namespace["set_run_terminal"].assert_not_awaited()
        owner = self.namespace["set_run_running"].await_args.kwargs["worker_id"]
        self.namespace["AgentRunController"].assert_called_once_with(
            "run-1", worker_id=owner
        )
        self.namespace["finalize_run"].assert_awaited_once()
        self.assertEqual(self.run.agent_status, "completed")

    async def test_initial_stream_publication_failure_releases_before_execution(self):
        self.namespace["write_stream_event"].side_effect = RedisConnectionError("offline")
        with self.assertRaises(RetryJob):
            await self.process({"worker_id": "worker-test", "job_try": 1}, "run-1")
        self.controller.close.assert_awaited_once()
        self.namespace["finalize_run"].assert_not_awaited()
        self.namespace["release_run_for_retry"].assert_awaited_once()
        self.namespace["set_run_terminal"].assert_not_awaited()

    async def test_connection_failures_retry_only_during_preparation_and_within_budget(self):
        errors = (
            ConnectionError("offline"), TimeoutError("timeout"),
            RedisConnectionError("offline"), RedisTimeoutError("timeout"),
            DisconnectionError("offline"), OperationalError(None, None, ConnectionError("offline")),
        )
        for error in errors:
            with self.subTest(error=type(error)):
                self.namespace["_get_user"].side_effect = error
                release = self.namespace["release_run_for_retry"]
                terminal = self.namespace["set_run_terminal"]
                release.reset_mock()
                terminal.reset_mock()
                with self.assertRaises(RetryJob) as retry:
                    await self.process({"job_try": 2}, "run-1")
                self.assertIs(retry.exception.__cause__, error)
                release.assert_awaited_once()
                terminal.assert_not_awaited()
                with self.assertRaises(type(error)):
                    await self.process({"job_try": 3}, "run-1")
                release.assert_awaited_once()
                terminal.assert_awaited_once_with(
                    "run-1", worker_id=ANY, status="failed", error=str(error), error_type=type(error).__name__,
                )
        self.controller.start.assert_not_called()

    async def test_stream_connection_failure_is_finalized_without_replaying_agent(self):
        self.stream_error = ConnectionError("offline")
        with self.assertRaises(ConnectionError):
            await self.process({"worker_id": "worker-test", "job_try": 1}, "run-1")
        self.assertEqual(self.run.agent_status, "failed")
        self.namespace["finalize_run"].assert_awaited_once()
        self.controller.close.assert_awaited_once()

    async def test_explicit_retry_job_exhaustion_stops_arq_retry(self):
        for error in (RetryJob("retryable"), self.retryable_error("retryable")):
            with self.subTest(error=type(error).__name__):
                self.namespace["set_run_terminal"].reset_mock()
                self.namespace["_get_user"].side_effect = error
                with self.assertRaises(RuntimeError) as raised:
                    await self.process({"worker_id": "worker-test", "job_try": 3}, "run-1")
                self.assertNotIsInstance(raised.exception, RetryJob)
                self.assertIs(raised.exception.__cause__, error)
                self.namespace["set_run_terminal"].assert_awaited_once_with(
                    "run-1", worker_id=ANY, status="failed", error="retryable", error_type=type(error).__name__,
                )

    async def test_retry_job_after_stream_start_is_finalized_without_retry(self):
        self.stream_error = RetryJob("retryable")
        with self.assertRaises(RuntimeError) as raised:
            await self.process({"worker_id": "worker-test", "job_try": 1}, "run-1")
        self.assertNotIsInstance(raised.exception, RetryJob)
        self.assertIs(raised.exception.__cause__, self.stream_error)
        self.assertEqual(self.run.agent_status, "failed")
        self.namespace["finalize_run"].assert_awaited_once()
        self.controller.close.assert_awaited_once()

    async def test_cancellation_on_retry_keeps_existing_pre_stream_flow(self):
        self.run.agent_status = "cancel_requested"
        await self.process({"worker_id": "worker-test", "job_try": 2}, "run-1")
        self.namespace["set_run_terminal"].assert_awaited_once_with("run-1", worker_id=ANY, status="cancelled")
        self.namespace["clear_agent_run_cancel_signal"].assert_awaited_once_with("run-1")
        self.namespace["AgentRunController"].assert_not_called()

    async def test_terminal_run_is_not_restarted_on_retry(self):
        for status in ("completed", "failed", "cancelled", "interrupted"):
            with self.subTest(status=status):
                self.run.agent_status = status
                result = await self.process({"worker_id": "worker-test", "job_try": 2}, "run-1")
                self.assertEqual(result, {"run_id": "run-1", "status": status})
        self.namespace["set_run_running"].assert_not_awaited()

    async def test_missing_input_is_a_permanent_failure(self):
        self.namespace["_get_agent_input_msg"].return_value = None
        await self.process({"worker_id": "worker-test", "job_try": 1}, "run-1")
        self.namespace["set_run_terminal"].assert_awaited_once_with(
            "run-1", worker_id=ANY, status="failed", error="Input message not found: 1", error_type="LookupError",
        )

    async def test_business_error_chunk_is_not_retried(self):
        self.chunks = [{"status": "error", "error": "invalid", "error_type": "ValueError"}]
        await self.process({"worker_id": "worker-test", "job_try": 1}, "run-1")
        self.assertEqual(self.run.agent_status, "failed")
        self.namespace["finalize_run"].assert_awaited_once()

    async def test_user_cancellation_during_stream_is_not_retried(self):
        self.stream_error = asyncio.CancelledError()
        self.controller.is_cancelled.return_value = True
        result = await self.process({"worker_id": "worker-test", "job_try": 1}, "run-1")
        self.assertEqual(result, ("cancelled", True))
        self.controller.close.assert_awaited_once()

    async def test_infrastructure_cancellation_during_stream_marks_failed(self):
        self.stream_error = asyncio.CancelledError()
        self.controller.is_cancelled.return_value = False
        result = await self.process({"worker_id": "worker-test", "job_try": 1}, "run-1")
        self.assertEqual(result, ("failed", True))
        self.controller.close.assert_awaited_once()
        self.assertEqual(self.namespace["finalize_run"].await_args.kwargs["error_type"], "WorkerShutdownError")
        self.namespace["release_run_for_retry"].assert_not_awaited()

    async def test_controller_cleanup_exception_does_not_overwrite_completed_result(self):
        self.controller.close.side_effect = ConnectionError("closed")
        await self.process({"job_try": 1}, "run-1")
        self.assertEqual(self.run.agent_status, "completed")
        self.namespace["finalize_run"].assert_awaited_once()
        self.namespace["set_run_terminal"].assert_not_awaited()
        self.namespace["release_run_for_retry"].assert_not_awaited()

    async def test_shutdown_during_preparation_releases_claim_and_propagates_cancellation(self):
        started = asyncio.Event()

        async def blocked(**kwargs):
            started.set()
            await asyncio.Event().wait()

        self.namespace["_get_user"].side_effect = blocked
        task = asyncio.create_task(self.process({"job_try": 1}, "run-1"))
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.namespace["release_run_for_retry"].assert_awaited_once()
        self.namespace["set_run_terminal"].assert_not_awaited()
        self.namespace["finalize_run"].assert_not_awaited()

    async def test_preparation_shutdown_loses_race_to_durable_cancel(self):
        self.namespace["_get_user"].side_effect = asyncio.CancelledError()
        self.namespace["release_run_for_retry"].return_value = False
        self.namespace["set_run_terminal"].return_value = ("cancelled", True)
        result = await self.process({"job_try": 1}, "run-1")
        self.assertEqual(result, ("cancelled", True))
        self.namespace["clear_agent_run_cancel_signal"].assert_awaited_once_with("run-1")

    async def test_execution_timeout_settles_failure_without_retry_and_user_cancel_takes_priority(self):
        async def blocked(**kwargs):
            await asyncio.Event().wait()
            yield {}

        with patch.object(agent_run, "stream_agent_response", blocked), patch.object(
            agent_run, "config", SimpleNamespace(arq_job_timeout_seconds=0.05),
        ):
            for user_cancel in (False, True):
                self.run.agent_status = "queued"
                self.controller.is_cancelled.return_value = user_cancel
                result = await self.process({"job_try": 1}, "run-1")
                self.assertEqual(result, ("cancelled" if user_cancel else "failed", True))
                if not user_cancel:
                    self.assertEqual(self.namespace["finalize_run"].await_args.kwargs["error_type"], "ExecutionTimeout")
        self.namespace["release_run_for_retry"].assert_not_awaited()

    async def test_committed_yield_wins_over_delivery_interruption(self):
        async def committed(**kwargs):
            kwargs["on_settled"](TurnSettlement("run-1", "yielded", "turn", "next"))
            raise asyncio.CancelledError()
            yield {}

        with patch.object(agent_run, "stream_agent_response", committed):
            result = await self.process({"job_try": 1}, "run-1")
        self.assertEqual(result["status"], "yielded")
        self.namespace["notify_run_terminal"].assert_awaited_once_with("run-1", "yielded", "turn", next_run_id="next")
        self.namespace["finalize_run"].assert_not_awaited()
        self.namespace["release_run_for_retry"].assert_not_awaited()
        self.controller.close.assert_awaited_once()

    async def test_lease_loss_during_cancel_does_not_settle_for_another_worker(self):
        self.stream_error = asyncio.CancelledError()

        async def lost_lease():
            self.controller.lease_lost = True
            return True

        self.controller.is_cancelled.side_effect = lost_lease
        await self.process({"job_try": 1}, "run-1")
        self.namespace["finalize_run"].assert_not_awaited()
        self.namespace["set_run_terminal"].assert_not_awaited()

    async def test_value_error_during_preparation_is_not_retried(self):
        self.namespace["_get_user"].side_effect = ValueError("invalid")
        with self.assertRaises(ValueError):
            await self.process({"worker_id": "worker-test", "job_try": 1}, "run-1")
        self.namespace["set_run_terminal"].assert_awaited_once_with(
            "run-1", worker_id=ANY, status="failed", error="invalid", error_type="ValueError",
        )

    async def test_duplicate_claim_exits_before_loading_input_or_executing(self):
        self.namespace["set_run_running"].return_value = None
        await self.process({"worker_id": "worker-test"}, "run-1")
        for name in ("_get_agent_input_msg", "_get_user", "set_run_terminal", "finalize_run"):
            self.namespace[name].assert_not_awaited()
        self.namespace["AgentRunController"].assert_not_called()

    async def test_retry_releases_claim_and_generates_new_owner_token(self):
        self.namespace["_get_user"].side_effect = [
            self.retryable_error("retryable"), SimpleNamespace(uid="user-1"),
        ]
        first = {"worker_id": "worker-test", "job_try": 1}
        second = {"worker_id": "worker-test", "job_try": 2}
        with self.assertRaises(RetryJob):
            await self.process(first, "run-1")
        first_owner = self.namespace["set_run_running"].await_args.kwargs["worker_id"]
        self.namespace["release_run_for_retry"].assert_awaited_once_with(
            "run-1", worker_id=first_owner,
        )
        await self.process(second, "run-1")
        second_owner = self.namespace["set_run_running"].await_args.kwargs["worker_id"]
        self.assertNotEqual(first_owner, second_owner)
        self.assertTrue(first_owner.startswith("worker-test:"))
        self.assertEqual(
            self.namespace["finalize_run"].await_args.kwargs["worker_id"],
            second_owner,
        )
        self.assertEqual(first, {"worker_id": "worker-test", "job_try": 1})
        self.assertEqual(second, {"worker_id": "worker-test", "job_try": 2})

    async def test_shared_context_keeps_concurrent_run_owners_independent(self):
        loaded_count = 0
        both_loaded = asyncio.Event()

        async def load_run(run_id):
            nonlocal loaded_count
            run = SimpleNamespace(**{**vars(self.run), "id": run_id})
            loaded_count += 1
            if loaded_count == 2:
                both_loaded.set()
            await both_loaded.wait()
            return run

        self.namespace["_get_agent_run"].side_effect = load_run
        self.namespace["set_run_running"].return_value = SimpleNamespace(agent_status="running")
        context = {"worker_id": "worker-test", "job_try": 1}
        await asyncio.wait_for(
            asyncio.gather(
                self.process(context, "run-1"),
                self.process(context, "run-2"),
            ),
            timeout=5,
        )

        owners = {
            call.args[0]: call.kwargs["worker_id"]
            for call in self.namespace["set_run_running"].await_args_list
        }
        self.assertEqual(set(owners), {"run-1", "run-2"})
        self.assertEqual(len(set(owners.values())), 2)
        self.assertEqual(self.namespace["finalize_run"].await_count, 2)
        for call in self.namespace["finalize_run"].await_args_list:
            self.assertEqual(call.kwargs["worker_id"], owners[call.args[0]])
        self.assertEqual(context, {"worker_id": "worker-test", "job_try": 1})

    def test_worker_settings_configure_job_timeout_and_keep_result(self):
        settings = WorkerSettings
        self.assertGreater(settings.job_timeout, ARQ_JOB_TIMEOUT_SECONDS)
        self.assertEqual(settings.keep_result, 60)


if __name__ == "__main__":
    unittest.main()
