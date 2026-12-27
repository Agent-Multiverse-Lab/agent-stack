"""按当前执行和队头状态判定是否可以派发或转向。"""

from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import AgentRun, AgentRunRequest
from backend.services.agent_service.repositories import AgentRunRepository, AgentRunRequestQueueRepository
from backend.services.agent_service.schemas import QueueStateResponse


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def is_steerable_run(run: AgentRun | None) -> bool:
    """主会话和成员运行中可以转向。旧版无轮次的委派或恢复段缺少接续依据。"""
    if run is None or run.agent_status != "running":
        return False
    kind = getattr(run, "run_type", "chat")
    return kind == "chat" or (kind in {"resume", "subagent"} and bool(getattr(run, "turn_id", None)))


async def get_thread_queue_state(
    *,
    db: AsyncSession,
    uid: str,
    thread_id: str,
    head: AgentRunRequest | None = None,
    head_loaded: bool = False,
    queue_paused: bool = False,
    run_repo: AgentRunRepository | None = None,
    active_run: AgentRun | None = None,
    active_run_loaded: bool = False,
    pending_interaction: AgentRun | None = None,
    pending_interaction_loaded: bool = False,
) -> QueueStateResponse:
    """基于队头、活跃 Run、待回答中断与最新顶层 Run 实时派生队列五态。"""
    if not head_loaded:
        head = await AgentRunRequestQueueRepository(db).peek_queue_head_for_thread(
            thread_id
        )
    if head is None:
        return QueueStateResponse(status="idle")

    runs = run_repo or AgentRunRepository(db)
    if not active_run_loaded:
        active_run = await runs.get_latest_active_for_thread(
            uid=uid, thread_id=thread_id
        )
    if active_run is not None:
        return QueueStateResponse(status="running")

    if not pending_interaction_loaded:
        pending_interaction = await runs.get_pending_interaction_run(
            uid=uid, thread_id=thread_id
        )
    if pending_interaction is not None:
        return QueueStateResponse(
            status="interrupted",
            blocking_run_id=str(pending_interaction.id),
        )

    if queue_paused:
        return QueueStateResponse(status="paused", can_continue=True)

    latest_run = await runs.get_latest_top_level_for_thread(
        uid=uid, thread_id=thread_id
    )
    if latest_run is not None and str(latest_run.agent_status) in {
        "failed",
        "cancelled",
    }:
        if latest_run.finished_at is None:
            raise RuntimeError(f"终态 Run 缺少 finished_at：{latest_run.id}")
        if _as_utc(head.created_at) <= _as_utc(latest_run.finished_at):
            return QueueStateResponse(
                status="paused",
                paused_reason=str(latest_run.agent_status),  # type: ignore[arg-type]
                blocking_run_id=str(latest_run.id),
                can_continue=True,
            )

    return QueueStateResponse(status="ready")
