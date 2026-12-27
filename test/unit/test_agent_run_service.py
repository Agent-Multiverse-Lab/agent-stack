"""Agent Run 事件与取消辅助函数测试。"""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.infrastructure.queue.agent_runs import build_agent_chunk_envolope
from backend.services.agent_service.execution import runs as agent_run_service
from backend.services.agent_service.execution.sse import format_agent_run_sse


class AgentRunEventTest(unittest.IsolatedAsyncioTestCase):
    def test_event_rejects_client_control_of_identity_and_metadata(self):
        from pydantic import ValidationError

        from backend.api.router.public_v1.agents.schemas import MessageEvent

        event = {
            "type": "agent.session.input.message",
            "input": [{"role": "user", "content": [{"type": "input_text", "text": "你好"}]}],
            "options": {"model": "dashscope:qwen3.8-max"},
        }
        self.assertEqual(MessageEvent.model_validate(event).options.model, "dashscope:qwen3.8-max")
        for name in ("thread_id", "agent_id", "created_by_run_id", "model_spec", "request_metadata", "is_resume"):
            with self.subTest(name=name), self.assertRaises(ValidationError):
                MessageEvent.model_validate({**event, name: "untrusted"})

    def test_format_sse_uses_queue_envelope(self):
        envelope = build_agent_chunk_envolope(
            run_id="r1",
            event_type="agent.session.turn.completed",
            thread_id="thread-1",
            payload={"status": "completed"},
            created_at="2026-08-16T00:00:00+00:00",
        )
        frame = format_agent_run_sse("1-0", envelope)
        data = json.loads(
            next(line for line in frame.splitlines() if line.startswith("data: "))[6:]
        )

        self.assertIn("id: 1-0\n", frame)
        self.assertIn("event: agent.session.turn.completed\n", frame)
        self.assertEqual("agent_run", data["scope"])
        self.assertEqual("r1", data["run_id"])
        self.assertEqual("agent.session.turn.completed", data["type"])
        self.assertEqual("completed", data["status"])

    async def test_expired_stream_replays_snapshot_and_explicit_terminal(self):
        run = SimpleNamespace(agent_status="completed")
        message = SimpleNamespace(msg_metadata={"langgraph_message_id": "m"}, content="完整答案")
        with (
            patch.object(agent_run_service, "session_context", return_value=AsyncMock()),
            patch.object(agent_run_service.AgentRunRepository, "get_user_run", AsyncMock(return_value=run)),
            patch.object(agent_run_service.AgentMessageRepository, "get_run_result_message", AsyncMock(return_value=message)),
            patch.object(agent_run_service, "read_agent_run_events", AsyncMock(return_value=[])) as read,
        ):
            frames = [frame async for frame in agent_run_service.stream_agent_run_events(
                run_id="r", current_uid="u", thread_id="t", after_id="3-1",
            )]
        read.assert_awaited_once_with("r", after_id="3-1")
        snapshot, end = [json.loads(frame.split("data: ", 1)[1]) for frame in frames]
        self.assertEqual(snapshot["type"], "agent.session.turn.output_text.snapshot")
        self.assertEqual((snapshot["message_id"], snapshot["text"]), ("m", "完整答案"))
        self.assertEqual(end["type"], "agent.session.turn.completed")
        for frame, event in zip(frames, (snapshot, end), strict=True):
            self.assertIn(f"event: {event['type']}\n", frame)

    def test_decode_event_fields_from_redis_bytes(self):
        payload = agent_run_service._decode_event_fields(
            {b"event": b'{"type":"done"}'}
        )

        self.assertEqual({"type": "done"}, payload)

    async def test_subagent_progress_reads_nested_payload(self):
        envelope = build_agent_chunk_envolope(
            run_id="r1",
            event_type="agent.session.turn.failed",
            thread_id="thread-1",
            payload={"status": "failed", "error": "boom"},
            created_at="2026-08-16T00:00:00+00:00",
        )
        fields = {b"event": json.dumps(envelope).encode()}

        with patch(
            "backend.services.agent_service.execution.runs.read_recent_agent_run_stream_events",
            return_value=[(b"1-0", fields)],
        ):
            progress = await agent_run_service.read_subagent_progress(run_id="r1")

        self.assertEqual("failed", progress["status"])
        self.assertTrue(progress["terminal"])
        self.assertEqual("boom", progress["error"])
        self.assertEqual(envelope, progress["events"][0]["payload"])

    async def test_user_cancel_rejects_direct_subagent_cancellation(self):
        sub_run = SimpleNamespace(
            id="sub-1",
            uid="user-1",
            thread_id="thread-sub-1",
            agent_id="search_agent",
            run_type="subagent",
            agent_status="running",
        )
        repo = SimpleNamespace(
            get_user_run=AsyncMock(return_value=sub_run),
            cascade_cancel_descendants=AsyncMock(return_value=([], [])),
            request_cancel=AsyncMock(),
        )
        db = SimpleNamespace(commit=AsyncMock())
        with patch(
            "backend.services.agent_service.execution.turns.AgentRunRepository",
            return_value=repo,
        ):
            with self.assertRaisesRegex(
                agent_run_service.AgentRunConflictError,
                "子智能体运行不支持直接取消",
            ):
                await agent_run_service.cancel_agent_run(
                    run_id="sub-1",
                    current_user_id="user-1",
                    db=db,
                )
        repo.request_cancel.assert_not_awaited()
        db.commit.assert_not_awaited()

    async def test_cancel_unresumed_interrupted_run_without_redis_signal(self):
        interrupted_run = SimpleNamespace(
            id="run-int-1",
            uid="user-1",
            thread_id="thread-1",
            agent_id="LeaderAgent",
            run_type="chat",
            agent_status="interrupted",
        )
        cancelled_run = SimpleNamespace(
            id="run-int-1",
            uid="user-1",
            thread_id="thread-1",
            agent_id="LeaderAgent",
            run_type="chat",
            agent_status="cancelled",
        )
        repo = SimpleNamespace(
            get_user_run=AsyncMock(return_value=interrupted_run),
            cascade_cancel_descendants=AsyncMock(return_value=([], [])),
            request_cancel=AsyncMock(return_value=cancelled_run),
        )
        db = SimpleNamespace(commit=AsyncMock())
        publish_mock = AsyncMock()
        with (
            patch(
                "backend.services.agent_service.execution.turns.AgentRunRepository",
                return_value=repo,
            ),
            patch(
                "backend.services.agent_service.execution.runs.publish_agent_run_cancel_signal",
                publish_mock,
            ),
        ):
            result = await agent_run_service.cancel_agent_run(
                run_id="run-int-1",
                current_user_id="user-1",
                db=db,
            )
        self.assertEqual(result["status"], "cancelled")
        db.commit.assert_awaited_once()
        publish_mock.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
