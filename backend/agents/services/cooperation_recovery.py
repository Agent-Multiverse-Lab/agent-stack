"""在原会话和轮次内消费协作等待点，按中断 ID 构造恢复执行。"""

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from backend.agents.repositories import AgentRunRepository, AgentSessionRepository, AgentTurnRepository
from backend.agents.services.run_creation import create_resume_run
from backend.database.models import AgentRun, AgentSession, AgentTurn


async def recover_wait(db: AsyncSession, turn_id: str, *, now: datetime | None = None) -> AgentRun | None:
    """按会话、Run、Turn 顺序加锁。消息重投、轮询和取消在同一等待点上竞争。"""
    turn = await db.get(AgentTurn, turn_id)
    if not turn or not turn.current_run_id or turn.status != "waiting":
        return None
    member = await db.get(AgentSession, turn.agent_session_id)
    if not member:
        return None
    session = await AgentSessionRepository(db).get_agent_session_by_thread_id_for_user(
        member.thread_id, member.uid, for_update=True,
    )
    if not session:
        return None
    runs, turns = AgentRunRepository(db), AgentTurnRepository(db)
    previous = await runs.lock_user_run(run_id=turn.current_run_id, uid=session.uid, thread_id=session.thread_id)
    current = await turns.lock_turn(turn_id)
    if (not previous or previous.agent_status != "interrupted" or previous.error_type != "cooperation_wait"
            or not current or current.status != "waiting" or current.current_run_id != previous.id):
        return None
    point = current.waitpoint or {}
    if point.get("kind") != "cooperation" or point.get("run_id") != previous.id or not point.get("groups"):
        return None
    answers = await turns.ready_responses(point["groups"], now or datetime.now(UTC))
    if not answers:
        return None
    successor = await create_resume_run(
        runs, turns, current, session, previous, request_id=str(uuid4()),
        metadata={"cooperation_resume": {"groups": point["groups"]}, "resume": {"answers": answers}},
    )
    previous.run_metadata = {**(previous.run_metadata or {}), "next_run_id": successor.id}
    await db.flush()
    return successor
