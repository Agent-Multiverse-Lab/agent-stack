"""应用 API 不开放内部控制命令、元数据、工作目录和原始运行事件。"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.agents.repositories import AgentRunRepository, AgentSessionRepository
from backend.agents.services import session_service
from backend.agents.services.request_service import SubmitAgentRunRequestInput, submit_agent_run_request
from backend.agents.services.thread_access import require_root_thread
from backend.agents.services.turn_service import TurnService
from backend.database.models import AgentInputReceipt, AgentRunRequest, ApiApplication, User
from backend.exception import AgentRunConflictError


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
                model_spec=self.app.model_spec,
            ),
        )
        return {"input_id": result.request_id}

    async def result(self, session_id: str, input_id: str) -> dict:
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
            return {"input_id": input_id, "status": item.status}
        run = await AgentRunRepository(self.db).get_user_run(
            run_id=item.dispatched_run_id, uid=self.user.uid, thread_id=session_id,
        )
        if not run or not run.turn_id or run.agent_session_id != session.id or run.request_id != input_id:
            raise AgentRunConflictError("输入与执行归属不一致")
        snapshot = await TurnService(self.db).get_turn_snapshot(
            uid=self.user.uid, thread_id=session_id, turn_id=run.turn_id,
        )
        output = snapshot["output"]
        return {"input_id": input_id, "status": snapshot["status"], "output": output["content"] if output else None}

    async def _require_session(self, session_id: str):
        session = await require_root_thread(AgentSessionRepository(self.db), self.user.uid, session_id)
        if session.agent_id != self.app.agent_id:
            raise LookupError("会话不存在")
        return session
