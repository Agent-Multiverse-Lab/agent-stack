"""在调用方持有的会话事务内创建执行段并绑定输入。"""

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import AgentRun, AgentRunRequest, AgentSession, AgentTurn
from backend.services.agent_service.errors import AgentRunConflictError
from backend.services.agent_service.repositories import (
    AgentMessageRepository,
    AgentRunRepository,
    AgentRunRequestQueueRepository,
    AgentTurnRepository,
)


async def create_turn_run(
    runs: AgentRunRepository,
    turns: AgentTurnRepository,
    turn: AgentTurn,
    session: AgentSession,
    *,
    agent_slug: str,
    request_id: str,
    trigger_message_id: int | None,
    run_metadata: dict,
    run_type: str,
    run_id: str | None = None,
    created_by_run_id: str | None = None,
) -> AgentRun:
    if turn.agent_session_id != session.id or turn.finished_at is not None:
        raise AgentRunConflictError("执行段必须属于本会话未结束的轮次")
    run = await runs.create_run(
        turn_id=str(turn.id), run_id=run_id or str(uuid4()),
        thread_id=str(session.thread_id), agent_session_id=int(session.id), uid=str(session.uid),
        agent_slug=agent_slug, request_id=request_id, trigger_message_id=trigger_message_id,
        run_type=run_type, created_by_run_id=created_by_run_id, run_metadata=run_metadata,
    )
    await turns.set_current(turn, run)
    return run


async def create_resume_run(
    runs: AgentRunRepository, turns: AgentTurnRepository, turn: AgentTurn, session: AgentSession,
    previous: AgentRun, *, request_id: str, metadata: dict,
) -> AgentRun:
    """等待点只消费一次，恢复沿用原会话、原 Turn 和前段模型。"""
    if (previous.turn_id != turn.id or previous.agent_session_id != session.id or previous.uid != session.uid
            or previous.thread_id != session.thread_id or previous.agent_id != session.agent_id
            or previous.agent_status != "interrupted" or turn.current_run_id != previous.id):
        raise AgentRunConflictError("恢复执行与当前轮次或会话不匹配")
    parent = previous.run_metadata or {}
    metadata = dict(metadata)
    for key in ("skills", "preload_skills", "tool_approval_mode"):
        metadata.pop(key, None)
        if key in parent:
            metadata[key] = parent[key]
    model = parent.get("model_spec")
    if not isinstance(model, str) or not model:
        raise ValueError("父 Run 缺少模型配置")
    return await create_turn_run(
        runs, turns, turn, session, agent_slug=previous.agent_id, request_id=request_id,
        trigger_message_id=None, run_type="resume", created_by_run_id=previous.id,
        run_metadata={**metadata, "model_spec": model},
    )


class RunCreation:
    def __init__(self, db: AsyncSession):
        self.turns = AgentTurnRepository(db)
        self.runs = AgentRunRepository(db)
        self.messages = AgentMessageRepository(db)
        self.queue = AgentRunRequestQueueRepository(db)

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
        return await create_turn_run(
            self.runs, self.turns,
            turn, agent_session, run_id=run_id,
            agent_slug=agent_slug,
            request_id=request_id,
            trigger_message_id=trigger_message_id,
            run_type="subagent" if created_by_run_id else "chat",
            created_by_run_id=created_by_run_id,
            run_metadata=run_metadata,
        )

    async def dispatch_request(
        self, agent_session: AgentSession, request: AgentRunRequest, *,
        run_metadata: dict, run_id: str | None = None, continuing: AgentTurn | None = None,
    ) -> AgentRun:
        """首次派发和安全点接续共享同一套输入绑定及请求回执逻辑。"""
        if request.uid != agent_session.uid or request.thread_id != agent_session.thread_id:
            raise AgentRunConflictError("请求不属于当前会话")
        if continuing is None:
            turn = await self.turns.create_turn(int(agent_session.id))
        else:
            turn = continuing
            if turn.status != "running" or request.dispatch_policy != "steer" or request.status != "queued":
                raise AgentRunConflictError("转向请求不属于正在执行的轮次")
            run_metadata = {**run_metadata, "previous_run_id": turn.current_run_id}
        source = (request.agent_request_config or {}).get("delegated_by")
        run = await create_turn_run(
            self.runs, self.turns,
            turn, agent_session, run_id=run_id,
            agent_slug=str(request.agent_id), request_id=str(request.request_id),
            trigger_message_id=int(request.trigger_message_id), run_type="subagent" if source else "chat",
            created_by_run_id=source, run_metadata=run_metadata,
        )
        if request.status == "queued":
            await self.messages.promote_queued_input_message(run)
        else:
            await self.messages.bind_input_message_to_run(run)
        now = datetime.now(UTC)
        await self.queue.mark_dispatched(str(request.request_id), run_id=str(run.id), now=now)
        request.status = "dispatched"
        request.dispatched_run_id = str(run.id)
        request.dispatched_at = request.updated_at = now
        return run
