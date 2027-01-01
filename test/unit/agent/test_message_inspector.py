"""消息用量、失败分类及事件流的公开边界。"""

import json
import unittest

from backend.infrastructure.database.models import AgentRun, Message
from backend.services.agent_service.event_types import AgentSessionEventType as EventType
from backend.services.agent_service.execution.sse import format_agent_run_sse
from backend.services.agent_service.execution.turns import _summarize_turn_usage
from backend.services.agent_service.sessions.public_items import model_usage
from backend.services.agent_service.sessions.public_resources import public_run, run_response


class MessageInspectorTest(unittest.TestCase):
    def test_optional_details_are_bounded_and_never_added_twice(self):
        counts = {"input_tokens": 8, "output_tokens": 2, "total_tokens": 10}
        message = Message(operation_id="call", execution_status="completed", usage={
            **counts,
            "input_token_details": {"cache_read": 0, "private": "hidden"},
            "output_token_details": {"reasoning": 2, "content": "hidden"},
            "provider": "hidden",
        })
        self.assertEqual(model_usage(message), {**counts, "cache_read_tokens": 0, "reasoning_tokens": 2})
        self.assertEqual(_summarize_turn_usage([message]), {
            **counts, "available": True, "complete": True, "operations": 1, "missing_operations": 0,
        })
        for bad in (True, -1, 9, 0.5, "1", None):
            with self.subTest(bad=bad):
                message.usage["input_token_details"]["cache_read"] = bad
                message.usage["output_token_details"]["reasoning"] = bad
                self.assertEqual(model_usage(message), counts)

    def test_zero_is_measured_but_missing_or_invalid_counts_are_not(self):
        counts = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        message = Message(operation_id="call", execution_status="completed", usage=counts)
        self.assertEqual(model_usage(message), counts)
        for usage in (None, {}, [], *({**counts, "total_tokens": bad} for bad in (False, -1, 0.5, "1"))):
            with self.subTest(usage=usage):
                message.usage = usage
                self.assertIsNone(model_usage(message))
                self.assertEqual(_summarize_turn_usage([message])["missing_operations"], 1)
        message.usage = counts
        message.execution_status = "interrupted"
        self.assertIsNone(model_usage(message))
        message.execution_status = "completed"
        message.operation_id = None
        self.assertIsNone(model_usage(message))

    def test_failure_kind_is_derived_from_known_types_only(self):
        run = AgentRun(id="run", agent_status="failed", error="hidden", run_metadata={"failure_kind": "hidden"})
        for error_type, kind in (
            ("ExecutionTimeout", "timeout"), ("WorkerShutdownError", "unavailable"),
            ("LeaseExpired", "unavailable"), ("OrphanedExecution", "unavailable"),
            ("output_persistence_error", "save"), ("resume_error", "resume"), ("hidden", "unknown"),
        ):
            with self.subTest(error_type=error_type):
                run.error_type = error_type
                for project in (public_run, run_response):
                    result = project(run)
                    self.assertEqual(result["metadata"], {"failure_kind": kind})
                    self.assertNotIn("hidden", str(result))
        run.agent_status = "cancelled"
        self.assertNotIn("failure_kind", run_response(run)["metadata"])

    def test_sse_replaces_the_entire_failure_payload_without_mutating_internal_events(self):
        payload = {"status": "wrong", "error": "hidden", "chunk": {"message": "hidden"}}
        for event, status, hint in (
            (EventType.FAILED, "failed", "执行失败"), (EventType.CANCELLED, "cancelled", "执行已取消"),
        ):
            envelope = {"event_type": event, "run_id": "run", "thread_id": "thread", "payload": payload}
            frame = format_agent_run_sse("4-1", envelope)
            data = json.loads(frame.split("data: ", 1)[1])
            self.assertEqual(data, {
                "scope": "agent_run", "type": event, "run_id": "run", "thread_id": "thread",
                "created_at": None, "status": status, "error": hint,
            })
            self.assertEqual(envelope["payload"]["chunk"]["message"], "hidden")
