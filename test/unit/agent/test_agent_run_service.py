"""Agent Run 输入校验、中断消息和 SSE 编码。"""

import json
import unittest

from langgraph.types import Interrupt
from pydantic import ValidationError

from backend.api.router.controller_v1.agents.schemas import InteractionRequired, MessageEvent, ResumeEvent, SessionEventCreate
from backend.infrastructure.database.models import AgentRun
from backend.infrastructure.queue.agent_runs import build_agent_chunk_envolope
from backend.services.agent_service.event_types import AgentSessionCommandType
from backend.services.agent_service.execution.queue_control import is_steerable_run
from backend.services.agent_service.execution.sse import format_agent_run_sse
from backend.services.agent_service.execution.waitpoints import build_agent_interrupt_message
from test.support.ask_user import ANSWERS, QUESTIONS


class AgentRunEventTest(unittest.TestCase):
    def test_session_commands_round_trip_through_discriminator(self):
        commands = {
            "agent.session.input.message": {"input": [{"role": "user", "content": [{"type": "input_text", "text": "你好"}]}]},
            "agent.session.input.resume": {"expected_run_id": "r", "response": {"type": "answer", "answers": {"q": "yes"}}},
            "agent.session.input.cancel": {"expected_run_id": "r"},
            "agent.session.input.continue": {},
            "agent.session.input.promote": {"input_id": "i"},
            "agent.session.input.cancel_input": {"input_id": "i"},
            "agent.session.tree.stop": {},
            "agent.session.tree.continue": {},
        }
        self.assertEqual(set(commands), set(AgentSessionCommandType))
        for name, fields in commands.items():
            with self.subTest(name=name):
                body = {"events": [{"type": name, **fields}]}
                request = SessionEventCreate.model_validate(body)
                self.assertIs(request.events[0].type, AgentSessionCommandType(name))
                self.assertEqual(request.model_dump(mode="json", exclude_unset=True), body)
        with self.assertRaises(ValidationError):
            SessionEventCreate.model_validate({"events": [{"type": "agent.session.turn.completed"}]})

    def test_event_rejects_client_control_of_identity_and_metadata(self):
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

    def test_steer_requires_running_chat_or_a_bound_turn(self):
        for kind, status, turn, expected in (
            ("chat", "running", None, True),
            ("chat", "cancel_requested", None, False),
            ("resume", "running", None, False),
            ("resume", "running", "turn", True),
            ("subagent", "running", "turn", True),
        ):
            with self.subTest(kind=kind, status=status, turn=turn):
                run = AgentRun(run_type=kind, agent_status=status, turn_id=turn)
                self.assertEqual(is_steerable_run(run), expected)


class InterruptMessageTest(unittest.TestCase):
    def test_single_question_reaches_message(self):
        question = QUESTIONS[0]
        for payload in (
            {"questions": question},
            Interrupt(value={"questions": question}),
            InteractionRequired(name="ask_user", created_by_run_id="parent-run", questions=[question]),
        ):
            with self.subTest(payload=payload):
                message = build_agent_interrupt_message(payload, thread_id="thread-1", run_id="parent-run")
                self.assertEqual(message["questions"], [question])

    def test_missing_or_empty_questions_use_default(self):
        for payload in ({}, {"questions": []}, Interrupt(value={})):
            with self.subTest(payload=payload):
                message = build_agent_interrupt_message(payload, thread_id="thread-1", run_id="parent-run")
                self.assertEqual([q["question_id"] for q in message["questions"]], ["continue_confirmation"])

    def test_explicit_null_questions_raise(self):
        for payload in ({"questions": None}, Interrupt(value={"questions": None})):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                build_agent_interrupt_message(payload, thread_id="thread-1", run_id="parent-run")


class ResumeRequestTest(unittest.TestCase):
    def test_answers_request_and_thread_response(self):
        request = ResumeEvent(
            type="agent.session.input.resume", turn_id="one", waitpoint_id="question", expected_run_id="parent-run",
            response={"type": "answer", "answers": ANSWERS},
        )
        self.assertEqual(request.response.answers, ANSWERS)
        response = InteractionRequired(name="ask_user", created_by_run_id="parent-run", questions=QUESTIONS)
        self.assertEqual(response.model_dump()["questions"], QUESTIONS)
