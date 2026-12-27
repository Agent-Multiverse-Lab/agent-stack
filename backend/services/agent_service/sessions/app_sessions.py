"""应用 API 不开放内部控制命令、元数据、工作目录和原始运行事件。"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import AgentInputReceipt, AgentRun, AgentRunRequest, ApiApplication, User
from backend.services.agent_service.errors import AgentRunConflictError
from backend.services.agent_service.execution.app_waitpoints import pending_action
from backend.services.agent_service.execution.requests import SubmitAgentRunRequestInput, submit_agent_run_request
from backend.services.agent_service.execution.runs import create_resume_agent_run
from backend.services.agent_service.execution.turns import TurnService
from backend.services.agent_service.repositories import AgentRepository, AgentRunRepository, AgentSessionRepository
from backend.services.agent_service.repositories.cooperation_runtime import lock_tree
from backend.services.agent_service.repositories.input_receipt import AgentInputReceiptRepository
from backend.services.agent_service.sessions import management as session_service
from backend.services.agent_service.sessions.access import require_root_thread


class AppSessions:
    def __init__(self, db: AsyncSession, app: ApiApplication, user: User):
        self.db = db
        self.app = app
        self.user = user

    async def create(self, title: str | None, key: str) -> dict:
        session = await session_service.create_thread(
            self.db, uid=self.user.uid, agent_id=self.app.agent_id, title=title,
            metadata={"model_spec": self.app.model_spec}, idempotency_key=key,
        )
        await self.db.commit()
        return {"session_id": session.thread_id, "title": session.title, "agent_id": session.agent_id}

    async def list_sessions(self, limit: int, cursor: str | None) -> dict:
        page = await session_service.list_threads(self.db, uid=self.user.uid, limit=limit, cursor=cursor)
        return {
            "items": [
                {"session_id": row["thread_id"], "title": row["title"], "agent_id": row["agent_id"]}
                for row in page["items"] if row["agent_id"] == self.app.agent_id
            ],
            "next_cursor": page["next_cursor"],
        }

    async def submit(self, session_id: str, text: str, key: str) -> dict:
        await self._require_session(session_id)
        result = await submit_agent_run_request(
            db=self.db, current_user=self.user,
            request_input=SubmitAgentRunRequestInput(
                agent_id=self.app.agent_id, thread_id=session_id, query=text, idempotency_key=key,
                model_spec=self.app.model_spec, request_metadata={"tool_approval_mode": "default"},
            ),
        )
        return {"input_id": result.request_id}

    async def _input(self, session_id: str, input_id: str) -> tuple[AgentRunRequest, AgentRun | None]:
        session = await self._require_session(session_id)
        item = await self.db.scalar(
            select(AgentRunRequest).join(AgentInputReceipt, AgentInputReceipt.input_id == AgentRunRequest.request_id)
            .where(
                AgentRunRequest.uid == self.user.uid, AgentRunRequest.thread_id == session_id,
                AgentRunRequest.agent_id == self.app.agent_id, AgentRunRequest.request_id == input_id,
                AgentInputReceipt.event_type == "message", AgentInputReceipt.uid == self.user.uid,
                AgentInputReceipt.thread_id == session_id,
            )
        )
        if not item:
            raise LookupError("输入不存在")
        if not item.dispatched_run_id:
            return item, None
        run = await AgentRunRepository(self.db).get_user_run(
            run_id=item.dispatched_run_id, uid=self.user.uid, thread_id=session_id,
        )
        if (
            not run or not run.turn_id or run.agent_session_id != session.id or run.request_id != input_id
            or run.agent_id != self.app.agent_id or run.run_type != "chat"
        ):
            raise AgentRunConflictError("输入与执行归属不一致")
        return item, run

    async def result(self, session_id: str, input_id: str) -> dict:
        item, run = await self._input(session_id, input_id)
        if run is None:
            return {"input_id": input_id, "status": item.status}
        snapshot = await TurnService(self.db).get_turn_snapshot(
            uid=self.user.uid, thread_id=session_id, turn_id=run.turn_id,
        )
        if snapshot["status"] in {"requires_action", "in_progress"}:
            action = await pending_action(self.db, run)
            if action:
                return {"input_id": input_id, "status": "requires_action", "pending_interaction": action.public}
            if snapshot["status"] == "requires_action":
                raise AgentRunConflictError("人工等待点已变化，请重新读取输入结果")
        output = snapshot["output"]
        return {"input_id": input_id, "status": snapshot["status"], "output": output["content"] if output else None}

    async def answer(
        self, session_id: str, input_id: str, waitpoint_id: str, answers: dict[str, str], key: str,
    ) -> dict:
        # 先验证根会话，再按现有整树锁序复核。一次输入可先后遇到多个子任务等待点。
        await self._require_session(session_id)
        root, _ = await lock_tree(self.db, self.user.uid, session_id)
        if root.thread_id != session_id or root.agent_id != self.app.agent_id:
            raise LookupError("会话不存在")
        _, first = await self._input(session_id, input_id)
        if first is None:
            raise AgentRunConflictError("输入尚未执行")
        receipt, replay = await AgentInputReceiptRepository(self.db).accept_locked(
            self.user.uid, session_id, key, "app.answer",
            {"input_id": input_id, "waitpoint_id": waitpoint_id, "answers": answers},
        )
        if replay:
            return {"input_id": input_id}
        if root.cooperation_stopped:
            raise AgentRunConflictError("协作树已停止")
        if not await AgentRepository(self.db).get_by_slug_for_run_type(self.app.agent_id):
            raise LookupError("智能体不可用")
        action = await pending_action(self.db, first)
        if action is None or action.public["waitpoint_id"] != waitpoint_id:
            raise AgentRunConflictError("等待点已变化或已消费")
        if action.run.thread_id != session_id and not await AgentRepository(self.db).get_by_slug_for_run_type(
            action.run.agent_id, run_type="subagent",
        ):
            raise LookupError("子任务智能体不可用")
        if action.public["name"] == "tool_approval" and any(
            value not in ("approve", "reject") for value in answers.values()
        ):
            raise ValueError("工具审批只能批准或拒绝")
        target = await TurnService(self.db).lock_control_target(
            uid=self.user.uid, thread_id=action.run.thread_id, turn_id=action.run.turn_id,
            expected_run_id=action.run.id, waitpoint_id=action.interrupt_id, root_thread_id=session_id,
        )
        await create_resume_agent_run(
            db=self.db, current_user=self.user, interrupted_run_id=target.id, thread_id=target.thread_id,
            agent_id=target.agent_id, receipt=receipt,
            request_metadata={"type": "resume", "request_id": receipt.id, "resume": {"answers": answers}},
        )
        return {"input_id": input_id}

    async def _require_session(self, session_id: str):
        session = await require_root_thread(AgentSessionRepository(self.db), self.user.uid, session_id)
        if session.agent_id != self.app.agent_id:
            raise LookupError("会话不存在")
        return session
