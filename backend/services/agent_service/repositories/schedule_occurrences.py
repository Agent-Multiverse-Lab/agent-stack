"""以计划行锁串行领取和重试。历史从实际输入及所属 Turn 读取执行进度。"""

from datetime import datetime

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import AgentRun, AgentRunRequest, AgentSchedule, AgentScheduleOccurrence, AgentSession, AgentTurn


def _live_session():
    return and_(
        AgentSession.uid == AgentSchedule.uid,
        AgentSession.thread_id == AgentSchedule.thread_id,
        AgentSession.deleted_at.is_(None),
    )


def schedule_views(uid: str):
    """保留会话已归档的计划，便于用户检查、暂停和删除。"""
    return (
        select(
            AgentSchedule.__table__,
            AgentSession.title.label("thread_title"),
            AgentSession.id.is_not(None).label("session_available"),
        )
        .outerjoin(AgentSession, _live_session())
        .where(AgentSchedule.uid == uid)
    )


async def lock_due_schedule(db: AsyncSession, now: datetime) -> AgentSchedule | None:
    return await db.scalar(
        select(AgentSchedule)
        .where(AgentSchedule.enabled.is_(True), AgentSchedule.next_fire_at <= now)
        .order_by(AgentSchedule.next_fire_at, AgentSchedule.schedule_id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )


async def has_pending_dispatch(db: AsyncSession, schedule_id: str) -> bool:
    pending = select(AgentScheduleOccurrence.occurrence_id).where(
        AgentScheduleOccurrence.schedule_id == schedule_id,
        AgentScheduleOccurrence.status == "dispatching",
    )
    return bool(await db.scalar(select(pending.exists())))


async def previous_work_active(db: AsyncSession, schedule: AgentSchedule) -> bool:
    """同一计划只允许一个未完成的触发。跳过时保留上次实际提交的请求标识。"""
    if await has_pending_dispatch(db, schedule.schedule_id):
        return True
    if not schedule.last_request_id:
        return False
    # last_request_id 同时覆盖迁移前的请求。首段 Run 让位或等待后，继续以 Turn 终态为准。
    live = (
        select(AgentRunRequest.request_id)
        .outerjoin(AgentRun, AgentRun.id == AgentRunRequest.dispatched_run_id)
        .outerjoin(AgentTurn, AgentTurn.id == AgentRun.turn_id)
        .where(
            AgentRunRequest.uid == schedule.uid,
            AgentRunRequest.thread_id == schedule.thread_id,
            AgentRunRequest.request_id == schedule.last_request_id,
            or_(
                AgentRunRequest.status == "queued",
                and_(
                    AgentRunRequest.status == "dispatched",
                    or_(
                        and_(AgentTurn.id.is_not(None), AgentTurn.finished_at.is_(None)),
                        and_(AgentRun.turn_id.is_(None), AgentRun.agent_status.in_(("pending", "running", "cancel_requested"))),
                    ),
                ),
            ),
        )
    )
    return bool(await db.scalar(select(live.exists())))


async def lock_dispatch(db: AsyncSession, occurrence_id: str, *, before: datetime | None = None):
    """禁用、删除和补偿先锁同一计划，再用新快照复查触发状态。"""
    schedule = await db.scalar(
        select(AgentSchedule)
        .join(AgentScheduleOccurrence)
        .where(AgentScheduleOccurrence.occurrence_id == occurrence_id)
        .with_for_update(of=AgentSchedule, skip_locked=before is not None)
        .execution_options(populate_existing=True)
    )
    if schedule is None:
        return None
    query = select(AgentScheduleOccurrence).where(
        AgentScheduleOccurrence.occurrence_id == occurrence_id,
        AgentScheduleOccurrence.status == "dispatching",
    )
    if before is not None:
        query = query.where(AgentScheduleOccurrence.updated_at <= before)
    occurrence = await db.scalar(query.execution_options(populate_existing=True))
    return (schedule, occurrence) if occurrence else None


async def stale_dispatches(db: AsyncSession, before: datetime, limit: int):
    return (await db.scalars(
        select(AgentScheduleOccurrence.occurrence_id)
        .where(AgentScheduleOccurrence.status == "dispatching", AgentScheduleOccurrence.updated_at <= before)
        .order_by(AgentScheduleOccurrence.updated_at, AgentScheduleOccurrence.occurrence_id)
        .limit(limit)
    )).all()


async def occurrence_history(db: AsyncSession, uid: str, schedule_id: str, *, limit: int, offset: int, occurrence_id: str | None = None):
    item = AgentScheduleOccurrence
    query = (
        select(
            item.occurrence_id, item.scheduled_for, item.created_at, item.updated_at, item.status, item.trigger,
            func.coalesce(item.error, AgentRunRequest.error).label("error"),
            and_(AgentSession.id.is_not(None), AgentRunRequest.request_id.is_not(None)).label("session_available"),
            AgentRunRequest.request_id, AgentRunRequest.status.label("request_status"),
            AgentTurn.id.label("turn_id"), AgentTurn.status.label("turn_status"),
            AgentTurn.current_run_id.label("run_id"),
        )
        .select_from(item)
        .join(AgentSchedule, AgentSchedule.schedule_id == item.schedule_id)
        .outerjoin(AgentSession, _live_session())
        .outerjoin(AgentRunRequest, and_(
            AgentRunRequest.request_id == item.occurrence_id, AgentRunRequest.uid == uid,
            AgentRunRequest.thread_id == AgentSchedule.thread_id,
        ))
        .outerjoin(AgentRun, AgentRun.id == AgentRunRequest.dispatched_run_id)
        .outerjoin(AgentTurn, AgentTurn.id == AgentRun.turn_id)
        .where(AgentSchedule.uid == uid, item.schedule_id == schedule_id)
        .order_by(item.scheduled_for.desc())
        .limit(limit).offset(offset)
    )
    if occurrence_id:
        query = query.where(item.occurrence_id == occurrence_id)
    return (await db.execute(query)).mappings().all()
