"""Worker 的公开事件和队列配置契约。"""

import unittest

from arq.worker import get_kwargs

from backend.services.agent_service.event_types import AgentSessionEventType as Event
from backend.worker.app import ARQ_JOB_TIMEOUT_SECONDS, ARQ_KEEP_RESULT_SECONDS, WorkerSettings
from backend.worker.jobs.agent_run import process_agent_run
from backend.worker.lease import WORKER_MAX_TRIES
from backend.worker.stream import StreamEventSmoother, map_stream_event


class WorkerEventTest(unittest.IsolatedAsyncioTestCase):
    async def test_public_updates_exclude_private_snapshots_and_non_delta_buffering(self):
        state = {"agent_todo": ["search"]}
        self.assertEqual(
            map_stream_event({"type": Event.STATE_UPDATED, "agent_state": state}),
            ("agent.session.state.updated", {"agent_state": state}),
        )
        for name in (Event.CHECKPOINT, "unknown"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "不支持的会话事件类型"):
                map_stream_event({"type": name})

        chunk = {"type": Event.TOOL_CALL_ADDED, "tool_call_id": "abc", "args": {"q": 1}}
        self.assertEqual(map_stream_event(chunk), (
            "agent.session.turn.tool_call.added", {"tool_call_id": "abc", "args": {"q": 1}},
        ))
        with self.assertRaises(ValueError):
            await StreamEventSmoother(run_id="run", character_limit=512).append(chunk, "t")

    def test_interaction_adds_origin_without_mutating_the_question(self):
        pending = {"name": "ask_user", "run_id": "parent", "questions": [{"question_id": "continue"}]}
        event, payload = map_stream_event({"status": "ask_human", "pending_interrupt": pending})
        self.assertEqual(event, "agent.session.turn.interaction.required")
        self.assertEqual(payload, {**pending, "created_by_run_id": "parent"})
        self.assertNotIn("created_by_run_id", pending)

    def test_worker_settings_leave_time_for_settlement_before_arq_timeout(self):
        options = get_kwargs(WorkerSettings)
        self.assertIn(process_agent_run, options["functions"])
        self.assertGreater(options["job_timeout"], ARQ_JOB_TIMEOUT_SECONDS)
        self.assertEqual(options["max_tries"], WORKER_MAX_TRIES)
        self.assertTrue(options["retry_jobs"])
        self.assertEqual(options["keep_result"], ARQ_KEEP_RESULT_SECONDS)
