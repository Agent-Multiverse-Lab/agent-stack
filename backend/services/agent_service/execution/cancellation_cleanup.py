"""取消或失败后清除未执行的图任务，保留已经落盘的工具结果。"""

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.graph import END, START
from sqlalchemy import and_, or_, select

from backend.infrastructure.database.models import Agent, AgentRun, AgentSession, AgentTurn
from backend.infrastructure.database.session import session_context
from backend.infrastructure.observability import logger
from backend.services.agent_service.base_agent import build_agent_input_config
from backend.services.agent_service.buildin import get_agent_class
from backend.services.agent_service.repositories import AgentRunRepository, AgentTurnRepository


class _MaintenanceModel(BaseChatModel):
    """维护操作只读写图状态，不加载模型密钥或启动 MCP。"""

    @property
    def _llm_type(self):
        return "checkpoint-maintenance"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        raise RuntimeError("取消等待时禁止调用模型")


def _unfinished_calls(messages, *, failed: bool = False):
    results = set()
    for message in reversed(messages):
        if isinstance(message, ToolMessage):
            results.add(message.tool_call_id)
        if isinstance(message, AIMessage):
            return [
                ToolMessage(
                    id=f"unfinished:{message.id}:{call['id']}", tool_call_id=call["id"],
                    content="[执行中断，结果未知]" if failed else "[已取消]", status="error",
                )
                for call in message.tool_calls if call["id"] not in results
            ]
    return []


async def clear_waitpoint(graph, config: dict, *, failed: bool = False) -> None:
    """END 先接收并行节点已完成的写入，重试时只填补缺失的工具结果。"""
    state = await graph.aget_state(config)
    if state.next or state.interrupts:
        await graph.aupdate_state(config, None, as_node=END)
        state = await graph.aget_state(config)
    missing = _unfinished_calls(state.values.get("messages", []), failed=failed)
    if missing:
        await graph.aupdate_state(config, {"messages": missing}, as_node=START)
        await graph.aupdate_state(config, None, as_node=END)
    final = await graph.aget_state(config)
    if final.next or final.interrupts or _unfinished_calls(final.values.get("messages", [])):
        raise RuntimeError("等待点清理未完成")


async def _cleanup_graph(db, session, run):
    backend = (session.agent_session_metadata or {}).get("backend_id")
    if not backend:
        backend = await db.scalar(select(Agent.backend_id).where(Agent.slug == run.agent_id))
    agent = get_agent_class(backend)()
    context = agent.agent_context(
        uid=run.uid, thread_id=run.thread_id, run_id=run.id, request_id=run.request_id or run.id,
    )
    graph = await agent._build_agent(context, tools=list(agent.builtin_tools), chat_model=_MaintenanceModel())
    await clear_waitpoint(graph, build_agent_input_config(context), failed=run.agent_status == "failed")


async def finish_checkpoint_cleanup(turn_id: str) -> bool:
    """按会话、Run、Turn 加锁。清理失败不改写已落盘的执行结论。"""
    async with session_context() as db:
        target = await db.get(AgentTurn, turn_id)
        if not target or target.status not in {"cancel_requested", "failed"} or not target.current_run_id:
            return False
        session = await db.scalar(
            select(AgentSession).where(AgentSession.id == target.agent_session_id).with_for_update()
        )
        if session is None:
            return False
        run = await AgentRunRepository(db).get_run(str(target.current_run_id), for_update=True)
        turns = AgentTurnRepository(db)
        turn = await turns.lock_turn(turn_id)
        if (
            not run or not turn or run.turn_id != turn.id or run.agent_session_id != session.id
            or run.uid != session.uid or run.thread_id != session.thread_id or turn.current_run_id != run.id
            or run.runtime_cleanup_pending
        ):
            return False
        cancelling = run.agent_status == "cancelled" and turn.status == "cancel_requested"
        failed = run.agent_status == "failed" and turn.status == "failed" and run.checkpoint_cleanup_pending
        if not (cancelling or failed):
            return False
        if turn.waitpoint and turn.waitpoint.get("run_id") != run.id:
            raise ValueError("等待点与待清理执行不匹配")
        if session.deleted_at is None and (turn.waitpoint or run.checkpoint_cleanup_pending):
            await _cleanup_graph(db, session, run)
        run.checkpoint_cleanup_pending = False
        if cancelling:
            await turns.sync_run(run, cancellation_cleaned=True)
        return True


async def reconcile_checkpoints() -> int:
    async with session_context() as db:
        ids = (await db.execute(
            select(AgentTurn.id).join(AgentRun, AgentTurn.current_run_id == AgentRun.id)
            .where(
                AgentRun.runtime_cleanup_pending.is_(False),
                or_(
                    AgentRun.checkpoint_cleanup_pending.is_(True),
                    and_(AgentTurn.status == "cancel_requested", AgentRun.agent_status == "cancelled"),
                ),
            )
        )).scalars().all()
    failures = completed = 0
    for turn_id in ids:
        try:
            completed += int(await finish_checkpoint_cleanup(turn_id))
        except Exception:
            failures += 1
            logger.exception("检查点清理待下次重试：turn_id=%s", turn_id)
    if failures:
        raise RuntimeError(f"{failures} 个检查点未能清理")
    return completed
