"""调用方持有会话锁并管理事务。只有实际派发的任务才创建 Turn。"""

from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from backend.agents.repositories import AgentRunRepository, AgentTurnRepository
from backend.database.models import AgentRun, AgentSession
from backend.exception import AgentRunConflictError


class TurnService:
    def __init__(self, db: AsyncSession):
        self.turns = AgentTurnRepository(db)
        self.runs = AgentRunRepository(db)

    async def start_turn(
        self,
        agent_session: AgentSession,
        *,
        agent_slug: str,
        request_id: str,
        trigger_message_id: int,
        run_metadata: dict,
        run_id: str | None = None,
        created_by_run_id: str | None = None,
    ) -> AgentRun:
        turn = await self.turns.create_turn(int(agent_session.id))
        return await self.runs.create_run(
            run_id=run_id or str(uuid4()),
            turn_id=str(turn.id),
            thread_id=str(agent_session.thread_id),
            agent_session_id=int(agent_session.id),
            uid=str(agent_session.uid),
            agent_slug=agent_slug,
            request_id=request_id,
            trigger_message_id=trigger_message_id,
            run_type="subagent" if created_by_run_id else "chat",
            created_by_run_id=created_by_run_id,
            run_metadata=run_metadata,
        )

    async def resume_turn(self, parent: AgentRun, *, request_id: str, run_metadata: dict) -> AgentRun:
        if getattr(parent, "turn_id", None):
            turn = await self.turns.lock_turn(str(parent.turn_id))
            if turn is None or turn.agent_session_id != parent.agent_session_id or turn.status != "waiting":
                raise AgentRunConflictError("当前轮次不可恢复")
            turn.status = "running"
        else:
            # 老数据首次人工恢复时，在同一事务补齐被中断 Run 的轮次。
            turn = await self.turns.create_turn(int(parent.agent_session_id))
            parent.turn_id = turn.id
        return await self.runs.create_run(
            run_id=str(uuid4()),
            turn_id=str(turn.id),
            thread_id=str(parent.thread_id),
            agent_session_id=int(parent.agent_session_id),
            uid=str(parent.uid),
            agent_slug=str(parent.agent_id),
            request_id=request_id,
            trigger_message_id=None,
            run_type="resume",
            created_by_run_id=str(parent.id),
            run_metadata=run_metadata,
        )
