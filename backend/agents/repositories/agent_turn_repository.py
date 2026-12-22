"""一轮任务的持久化及会话范围查询。"""

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from backend.database.models import AgentRun, AgentSession, AgentSessionRelation, AgentTurn

TURN_TERMINAL = frozenset({"completed", "cancelled", "failed"})


def get_turn_wait(run: AgentRun) -> dict | None:
    """只有由 Worker 挂起的 Run 才包含检查点等待条件。"""
    wait = (getattr(run, "run_metadata", None) or {}).get("turn_wait")
    return wait if isinstance(wait, dict) else None


class AgentTurnRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def create_turn(self, agent_session_id: int) -> AgentTurn:
        turn = AgentTurn(agent_session_id=agent_session_id, status="running")
        self.session.add(turn)
        await self.session.flush()
        return turn

    async def open_for_session(self, session_id: int) -> AgentTurn | None:
        result = await self.session.execute(
            select(AgentTurn).where(AgentTurn.agent_session_id == session_id, AgentTurn.finished_at.is_(None))
        )
        return result.scalar_one_or_none()

    async def lock_turn(self, turn_id: str) -> AgentTurn | None:
        result = await self.session.execute(
            select(AgentTurn)
            .where(AgentTurn.id == turn_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def sync_run(self, run: AgentRun) -> None:
        """调用方已锁定当前 Run。终态保持单向，旧版无轮次的 Run 沿用原逻辑。"""
        if not getattr(run, "turn_id", None):
            return
        turn = await self.lock_turn(str(run.turn_id))
        if turn is None or turn.finished_at is not None:
            return
        if turn.current_run_id is not None and turn.current_run_id != run.id:
            raise ValueError("非当前 Run 不能修改 Turn")
        turn.current_run_id = run.id
        status = str(run.agent_status)
        if status == "interrupted":
            interrupt = (run.run_metadata or {}).get("interrupt") or {}
            turn.status = "waiting"
            turn.waitpoint = {"run_id": run.id, "kind": "human", "id": interrupt.get("interrupt_id")}
        elif status == "pending" and (wait := get_turn_wait(run)):
            turn.status = "waiting"
            turn.waitpoint = {"run_id": run.id, "kind": "cooperation", "id": wait["token"]}
        elif status in {"running", "cancel_requested"}:
            turn.status = status
            turn.waitpoint = None
        elif status in TURN_TERMINAL:
            turn.status = status
            turn.waitpoint = None
            turn.result_run_id = run.id if status == "completed" else None
            turn.finished_at = run.finished_at or datetime.now(UTC)

    async def get_child(self, caller: AgentRun, thread_id: str) -> AgentSession | None:
        result = await self.session.execute(
            select(AgentSession)
            .join(AgentSessionRelation, AgentSessionRelation.child_agent_session_id == AgentSession.id)
            .where(
                AgentSession.thread_id == thread_id,
                AgentSession.uid == caller.uid,
                AgentSession.deleted_at.is_(None),
                AgentSessionRelation.uid == caller.uid,
                AgentSessionRelation.parent_agent_session_id == caller.agent_session_id,
                AgentSessionRelation.deleted_at.is_(None),
            )
            .with_for_update(of=AgentSession)
        )
        return result.scalar_one_or_none()

    async def delegated_turn(self, caller: AgentRun, turn_id: str) -> tuple[AgentTurn, AgentRun] | None:
        """仅允许当前会话通过有效的直接分支访问自己投递的轮次。"""
        origin = aliased(AgentRun)
        creator = aliased(AgentRun)
        edge = AgentSessionRelation
        result = await self.session.execute(
            select(AgentTurn, AgentRun)
            .select_from(AgentTurn)
            .join(AgentSession, AgentSession.id == AgentTurn.agent_session_id)
            .join(edge, edge.child_agent_session_id == AgentSession.id)
            .join(origin, origin.turn_id == AgentTurn.id)
            .join(creator, creator.id == origin.created_by_run_id)
            .join(AgentRun, AgentRun.turn_id == AgentTurn.id)
            .where(
                AgentTurn.id == turn_id,
                AgentSession.uid == caller.uid,
                AgentSession.deleted_at.is_(None),
                edge.uid == caller.uid,
                edge.deleted_at.is_(None),
                edge.parent_agent_session_id == caller.agent_session_id,
                creator.agent_session_id == caller.agent_session_id,
                creator.uid == caller.uid,
                origin.uid == caller.uid,
                origin.run_type == "subagent",
                AgentRun.uid == caller.uid,
                AgentRun.id == func.coalesce(AgentTurn.result_run_id, AgentTurn.current_run_id),
            )
            .limit(1)
            .execution_options(populate_existing=True)
        )
        row = result.one_or_none()
        return (row[0], row[1]) if row else None

    async def wait_ready(self, wait: dict) -> bool:
        """一个检查点可能有多个并行等待调用，逐一满足后一次性恢复。"""
        groups = wait["groups"]
        ids = {turn_id for group in groups for turn_id in group["turn_ids"]}
        rows = await self.session.execute(select(AgentTurn.id, AgentTurn.status).where(AgentTurn.id.in_(ids)))
        states = dict(rows.all())
        for group in groups:
            ready = all if group["mode"] == "all" else any
            # 目标被删除时也要恢复，让工具重新校验访问权限，避免永久等待。
            if not ready(
                turn_id not in states or states[turn_id] in TURN_TERMINAL for turn_id in group["turn_ids"]
            ):
                return False
        return True

    async def parent_waiters(self, turn_id: str) -> list[AgentRun]:
        origin = aliased(AgentRun)
        creator = aliased(AgentRun)
        result = await self.session.execute(
            select(AgentRun)
            .join(creator, creator.agent_session_id == AgentRun.agent_session_id)
            .join(origin, origin.created_by_run_id == creator.id)
            .where(
                origin.turn_id == turn_id,
                origin.run_type == "subagent",
                AgentRun.agent_status == "pending",
                AgentRun.uid == origin.uid,
                AgentRun.worker_id.is_(None),
            )
        )
        return [run for run in result.scalars() if get_turn_wait(run)]
