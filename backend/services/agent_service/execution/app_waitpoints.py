"""按应用输入定位当前可回答的人工等待点，隐藏内部运行标识。"""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from backend.infrastructure.database.models import AgentRun, AgentSession, AgentTurn
from backend.services.agent_service.errors import AgentRunConflictError
from backend.services.agent_service.execution.input_config import read_config_snapshot
from backend.services.agent_service.receipts import intent_hash
from backend.services.agent_service.repositories import AgentSessionRepository


@dataclass(frozen=True)
class AppWaitpoint:
    run: AgentRun
    interrupt_id: str
    public: dict


def _delegated_turns(first: AgentRun):
    """同时约束活跃会话树和输入来源链。复用的子会话中，其他输入的轮次没有授权。"""
    visible = AgentSessionRepository.accessible_sessions(
        first.uid, root_thread_id=first.thread_id,
    ).with_only_columns(AgentSession.id)
    turns = select(AgentTurn.id).where(
        AgentTurn.id == first.turn_id, AgentTurn.agent_session_id == first.agent_session_id,
        AgentTurn.status.in_(("running", "waiting")),
    ).cte("app_input_turns", recursive=True)
    sender, task = aliased(AgentRun), aliased(AgentRun)
    return turns.union(
        select(task.turn_id)
        .select_from(turns)
        .join(sender, sender.turn_id == turns.c.id)
        .join(task, task.created_by_run_id == sender.id)
        .where(
            sender.uid == first.uid, task.uid == first.uid, task.run_type == "subagent",
            task.turn_id.is_not(None), task.agent_session_id != first.agent_session_id,
            task.agent_session_id.in_(visible),
        )
    )


async def pending_action(db: AsyncSession, first: AgentRun) -> AppWaitpoint | None:
    """优先回答主会话，否则按创建顺序逐个呈现当前输入委派的人工等待。"""
    turns = _delegated_turns(first)
    row = (await db.execute(
        select(AgentTurn, AgentRun)
        .join(turns, turns.c.id == AgentTurn.id)
        .join(AgentRun, AgentRun.id == AgentTurn.current_run_id)
        .join(AgentSession, AgentSession.id == AgentTurn.agent_session_id)
        .where(
            AgentTurn.status == "waiting", AgentTurn.waitpoint["kind"].as_string() == "human",
            AgentRun.agent_status == "interrupted", AgentRun.turn_id == AgentTurn.id,
            AgentRun.agent_session_id == AgentSession.id, AgentRun.thread_id == AgentSession.thread_id,
            AgentRun.uid == first.uid, AgentSession.uid == first.uid, AgentSession.deleted_at.is_(None),
            AgentRun.agent_id == AgentSession.agent_id,
        )
        .order_by((AgentTurn.id == first.turn_id).desc(), AgentTurn.created_at, AgentTurn.id)
        .limit(1)
        .execution_options(populate_existing=True)
    )).one_or_none()
    if row is None:
        return None
    turn, run = row
    metadata = run.run_metadata or {}
    interrupt = metadata.get("interrupt")
    point = turn.waitpoint or {}
    interrupt_id = point.get("id")
    if (
        not isinstance(interrupt_id, str) or not interrupt_id or point.get("run_id") != run.id
        or not isinstance(interrupt, dict) or interrupt.get("interrupt_id") != interrupt_id
        or interrupt.get("run_id", run.id) != run.id or interrupt.get("thread_id", run.thread_id) != run.thread_id
        or interrupt.get("name") not in ("tool_approval", "ask_user")
        or not isinstance(interrupt.get("questions"), list) or not interrupt["questions"]
        or read_config_snapshot(metadata).get("tool_approval_mode", "default") != "default"
    ):
        raise AgentRunConflictError("当前输入没有可用的人工等待点")
    # 客户端只回传一次等待的标识和选择。实际参数、来源会话和轮次始终由服务端取得。
    token = intent_hash({
        "input": first.request_id, "run": run.id, "point": interrupt_id,
        "name": interrupt["name"], "questions": interrupt["questions"],
    })
    return AppWaitpoint(run, interrupt_id, {
        "waitpoint_id": token, "name": interrupt["name"],
        "source": "agent" if turn.id == first.turn_id else "subagent",
        "questions": interrupt["questions"],
    })
