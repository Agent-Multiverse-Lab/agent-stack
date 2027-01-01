"""验证多问题恢复协议与写入前的权限和输入校验。"""

from backend.infrastructure.database.models import AgentRun, AgentSession, AgentTurn, User
from backend.services.agent_service.execution import runs as agent_run_service
from backend.services.agent_service.execution.waitpoints import build_agent_interrupt_message
from test.support.ask_user import ANSWERS, QUESTIONS
from test.support.sqlite import SQLiteChatTestCase


class ResumeServiceTest(SQLiteChatTestCase):
    async def asyncSetUp(self):
        self.session.add(AgentSession(id=7, thread_id="thread-1", uid="user-1", agent_id="LeaderAgent", title="test"))
        self.session.flush()
        self.turn = AgentTurn(id="turn-1", agent_session_id=7, status="waiting",
                              waitpoint={"kind": "human", "id": "point-1", "run_id": "parent-run"})
        self.session.add(self.turn)
        self.session.flush()
        self.parent = AgentRun(
            id="parent-run", uid="user-1", thread_id="thread-1", agent_session_id=7, turn_id=self.turn.id,
            agent_id="LeaderAgent", agent_status="interrupted",
            run_metadata={"config_snapshot": {"backend_id": "LeaderAgent", "model_spec": "parent:model", "tool_approval_mode": "default"}, "interrupt": {"name": "ask_user", "questions": QUESTIONS}},
        )
        self.session.add(self.parent)
        self.turn.current_run_id = self.parent.id
        self.session.commit()

    async def submit(self, answers=None, uid="user-1", thread_id="thread-1", request_id="request-1", agent_id="LeaderAgent"):
        return await agent_run_service.create_resume_agent_run(
            db=self.db, current_user=self.session.query(User).filter_by(uid=uid).one(), interrupted_run_id="parent-run",
            agent_id=agent_id, thread_id=thread_id,
            request_metadata={"type": "resume", "request_id": request_id,
                              "resume": {"answers": ANSWERS if answers is None else answers}},
        )

    async def test_approval_rejects_foreign_owner_and_unsupported_decision(self):
        interrupt = build_agent_interrupt_message({
            "action_requests": [{"name": "execute", "args": {"command": "demo"}}],
        }, thread_id="thread-1", run_id="parent-run")
        self.parent.run_metadata = {**self.parent.run_metadata, "interrupt": interrupt}
        answers = {interrupt["questions"][0]["question_id"]: "approve"}
        with self.assertRaises(LookupError):
            await self.submit(answers, uid="user-2")
        with self.assertRaises(ValueError):
            await self.submit({next(iter(answers)): "edit"})
        self.assertEqual(self.session.query(AgentRun).count(), 1)

    async def test_resume_rejects_a_pending_resource_cleanup(self):
        self.parent.runtime_cleanup_pending = True
        with self.assertRaisesRegex(agent_run_service.AgentRunConflictError, "清理上一执行段"):
            await self.submit()
        self.assertEqual(self.session.query(AgentRun).count(), 1)

    async def test_stale_waitpoint_cannot_resume_a_different_segment(self):
        self.turn.waitpoint = {**self.turn.waitpoint, "run_id": "old-run"}
        with self.assertRaisesRegex(agent_run_service.AgentRunConflictError, "等待点"):
            await self.submit()
        self.assertEqual(self.session.query(AgentRun).count(), 1)

    async def test_absent_parent_model_does_not_accept_request_model(self):
        self.parent.run_metadata = {"interrupt": self.parent.run_metadata["interrupt"]}
        with self.assertRaisesRegex(ValueError, "父 Run 缺少模型配置"):
            await self.submit()
        self.assertEqual(self.session.query(AgentRun).count(), 1)

    async def test_resume_rejects_model_overrides(self):
        for override in (
            {"model_spec": "injected:model"},
            {"request_metadata": {"type": "resume", "model": "injected:model"}},
            {"request_metadata": {"type": "resume", "model_spec": "injected:model"}},
        ):
            values = {
                "db": self.db,
                "current_user": self.session.get(User, 1),
                "interrupted_run_id": "parent-run",
                "agent_id": "LeaderAgent",
                "thread_id": "thread-1",
                "request_metadata": {"type": "resume", "resume": {"answers": ANSWERS}},
                **override,
            }
            with self.subTest(override=override), self.assertRaisesRegex(ValueError, "不能指定模型"):
                await agent_run_service.create_resume_agent_run(**values)
        self.assertEqual(self.session.query(AgentRun).count(), 1)

    async def test_resume_endpoint_rejects_chat_type(self):
        with self.assertRaisesRegex(ValueError, "request_metadata.type"):
            await agent_run_service.create_resume_agent_run(
                db=self.db, current_user=self.session.get(User, 1), interrupted_run_id="parent-run",
                agent_id="LeaderAgent", thread_id="thread-1", request_metadata={"type": "chat"},
            )
        self.assertEqual(self.session.query(AgentRun).count(), 1)

    async def test_missing_extra_and_invalid_answers(self):
        for answers in ({}, {"database": "postgresql"}, {**ANSWERS, "extra": "x"},
                        {**ANSWERS, "database": "PostgreSQL"}, {**ANSWERS, "database": " postgresql "}):
            with self.subTest(answers=answers), self.assertRaises(ValueError):
                await self.submit(answers)
        self.assertEqual(self.session.query(AgentRun).count(), 1)

    async def test_invalid_parent_questions(self):
        for questions in ([], [QUESTIONS[0], QUESTIONS[0]], [None],
                          [{**QUESTIONS[0], "options": ["postgresql"]}]):
            self.parent.run_metadata = {"config_snapshot": {"backend_id": "LeaderAgent", "model_spec": "parent:model", "tool_approval_mode": "default"}, "interrupt": {"name": "ask_user", "questions": questions}}
            with self.subTest(questions=questions), self.assertRaises(ValueError):
                await self.submit()

    async def test_ownership_thread_and_status(self):
        with self.assertRaises(LookupError):
            await self.submit(uid="user-2")
        with self.assertRaises(agent_run_service.AgentRunConflictError):
            await self.submit(thread_id="another-thread")
        with self.assertRaises(agent_run_service.AgentRunConflictError):
            await self.submit(agent_id="another-agent")
        self.parent.agent_status = "completed"
        with self.assertRaises(agent_run_service.AgentRunConflictError):
            await self.submit()

    async def test_active_run_conflicts_for_new_resume(self):
        self.session.add(AgentRun(id="active", agent_id="LeaderAgent", thread_id="thread-1",
                                  agent_session_id=7, uid="user-1", agent_status="running"))
        with self.assertRaisesRegex(agent_run_service.AgentRunConflictError, "正在执行"):
            await self.submit()
        self.assertEqual(self.session.query(AgentRun).count(), 2)
