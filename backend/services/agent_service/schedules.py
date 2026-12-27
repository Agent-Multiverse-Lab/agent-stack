"""先持久化定时触发意图，再和普通输入一起提交该次派发结果。"""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import UUID, uuid4, uuid5

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database import get_session_maker
from backend.infrastructure.database.models import AgentSchedule, AgentScheduleOccurrence, AgentSession, User
from backend.infrastructure.observability import logger
from backend.services.agent_service.errors import AgentRunConflictError
from backend.services.agent_service.execution.requests import SubmitAgentRunRequestInput, submit_agent_run_request
from backend.services.agent_service.repositories import AgentRepository, AgentSessionRepository
from backend.services.agent_service.repositories.schedule_occurrences import (
    has_pending_dispatch,
    lock_dispatch,
    lock_due_schedule,
    occurrence_history,
    previous_work_active,
    schedule_views,
    stale_dispatches,
)
from backend.services.model_service import get_enabled_model


class _ScheduleFields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    model_spec: str | None = Field(default=None, min_length=1, max_length=512)
    interval_minutes: int | None = Field(default=None, ge=1, le=525600, description="null 表示仅执行一次")


class ScheduleCreate(_ScheduleFields):
    thread_id: str = Field(min_length=1, max_length=64)
    query: str = Field(min_length=1, max_length=32000)
    start_at: AwareDatetime


class ScheduleUpdate(_ScheduleFields):
    query: str | None = Field(default=None, min_length=1, max_length=32000)
    start_at: AwareDatetime | None = None
    enabled: bool | None = None


def _utc(value: datetime) -> datetime:
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


def _next_fire(due: datetime, minutes: int | None, now: datetime) -> datetime | None:
    """保留原始相位。停机错过的多个周期合并为一次。"""
    if minutes is None:
        return None
    period = timedelta(minutes=minutes)
    return due + ((now - due) // period + 1) * period


async def validate_target(db: AsyncSession, thread_id: str, uid: str, model_spec: str | None) -> AgentSession:
    thread = await AgentSessionRepository(db).get_agent_session_by_thread_id_for_user(thread_id, uid)
    if thread is None:
        raise LookupError("会话不存在")
    if not await AgentRepository(db).get_by_slug_for_run_type(str(thread.agent_id), "chat"):
        raise LookupError("智能体不存在或已停用")
    model = model_spec or (thread.agent_session_metadata or {}).get("model_spec")
    await get_enabled_model(db, model, category="chat")
    return thread


async def _created_schedule(db: AsyncSession, uid: str, key: UUID, signature: str) -> AgentSchedule | None:
    row = await db.scalar(select(AgentSchedule).where(AgentSchedule.uid == uid, AgentSchedule.create_key == str(key)))
    if row and row.create_signature != signature:
        raise AgentRunConflictError("该创建请求标识已用于其他内容")
    return row


async def create_schedule(db: AsyncSession, uid: str, data: ScheduleCreate, key: UUID | None = None) -> AgentSchedule:
    # 仅对提供幂等键的客户端记录原始内容摘要，后续编辑或时钟推进不影响重试。
    signature = sha256(data.model_dump_json().encode()).hexdigest() if key else None
    if key and (existing := await _created_schedule(db, uid, key, signature)):
        return existing
    start = data.start_at.astimezone(UTC)
    if start <= datetime.now(UTC):
        raise ValueError("首次执行时间必须在未来")
    thread = await validate_target(db, data.thread_id, uid, data.model_spec)
    row = AgentSchedule(
        schedule_id=uuid4().hex,
        name=data.name,
        create_key=str(key) if key else None,
        create_signature=signature,
        uid=uid,
        thread_id=data.thread_id,
        agent_id=thread.agent_id,
        query=data.query,
        model_spec=data.model_spec,
        next_fire_at=start,
        interval_minutes=data.interval_minutes,
    )
    db.add(row)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        if key and (existing := await _created_schedule(db, uid, key, signature)):
            return existing
        raise
    return row


async def list_schedules(db, uid, limit, offset):
    query = schedule_views(uid).order_by(AgentSchedule.created_at.desc(), AgentSchedule.schedule_id.desc())
    return (await db.execute(query.limit(limit).offset(offset))).mappings().all()


async def schedule_detail(db: AsyncSession, uid: str, schedule_id: str):
    query = schedule_views(uid).where(AgentSchedule.schedule_id == schedule_id)
    view = (await db.execute(query)).mappings().one_or_none()
    if view is None:
        raise LookupError("计划不存在")
    return view


async def get_schedule(db, uid, schedule_id, *, lock=False):
    query = select(AgentSchedule).where(AgentSchedule.uid == uid, AgentSchedule.schedule_id == schedule_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    row = (await db.scalars(query)).one_or_none()
    if row is None:
        raise LookupError("计划不存在")
    return row


async def set_enabled(db, uid, schedule_id, enabled):
    return await update_schedule(db, uid, schedule_id, ScheduleUpdate(enabled=enabled))


async def update_schedule(db: AsyncSession, uid: str, schedule_id: str, data: ScheduleUpdate) -> AgentSchedule:
    fields = data.model_fields_set
    if not fields or any(getattr(data, field) is None for field in fields & {"query", "start_at", "enabled"}):
        raise ValueError("请提供有效的更新字段")
    row = await get_schedule(db, uid, schedule_id, lock=True)
    # 已领取的派发在后续事务中读取计划内容。暂停可撤销派发，配置更新不能替换待发的输入。
    if fields - {"enabled"} and await has_pending_dispatch(db, schedule_id):
        raise AgentRunConflictError("正在派发任务，请稍后再编辑")
    now = datetime.now(UTC)
    next_fire = data.start_at.astimezone(UTC) if data.start_at else row.next_fire_at
    interval = data.interval_minutes if "interval_minutes" in fields else row.interval_minutes
    if data.start_at and next_fire <= now:
        raise ValueError("下次执行时间必须在未来")
    if data.enabled and next_fire is None:
        raise ValueError("一次性计划已结束")
    if interval and next_fire is None:
        raise ValueError("请指定下次执行时间")
    if data.enabled and not row.enabled and _utc(next_fire) <= now:
        if not interval:
            raise ValueError("一次性计划已过期")
        next_fire = _next_fire(_utc(next_fire), interval, now)
    if fields - {"enabled"} or data.enabled:
        model = data.model_spec if "model_spec" in fields else row.model_spec
        thread = await validate_target(db, row.thread_id, uid, model)
        if thread.agent_id != row.agent_id:
            raise ValueError("会话的智能体已变更，请新建计划")
    if data.enabled is False:
        await db.execute(
            update(AgentScheduleOccurrence)
            .where(
                AgentScheduleOccurrence.schedule_id == row.schedule_id,
                AgentScheduleOccurrence.status == "dispatching",
            )
            .values(status="cancelled", error="计划已停用")
        )
    for field in fields - {"start_at"}:
        setattr(row, field, getattr(data, field))
    row.next_fire_at = next_fire
    await db.commit()
    return row


async def delete_schedule(db, uid, schedule_id):
    await db.delete(await get_schedule(db, uid, schedule_id, lock=True))
    await db.commit()


async def list_occurrences(db: AsyncSession, uid: str, schedule_id: str, limit: int, offset: int):
    await get_schedule(db, uid, schedule_id)
    return await occurrence_history(db, uid, schedule_id, limit=limit, offset=offset)


async def _claim_due(db: AsyncSession, now: datetime) -> tuple[str, bool] | None:
    """一次提交推进时钟和记录意图。停机期间错过的多个周期只领取最早的一次。"""
    row = await lock_due_schedule(db, now)
    if row is None or row.next_fire_at is None:
        return None
    due = _utc(row.next_fire_at)
    occurrence_id = str(uuid5(UUID(row.schedule_id), due.isoformat()))
    row.next_fire_at = _next_fire(due, row.interval_minutes, now)
    row.enabled = row.next_fire_at is not None
    return occurrence_id, await _record_trigger(db, row, occurrence_id, now, due=due)


async def _record_trigger(
    db: AsyncSession, row: AgentSchedule, occurrence_id: str, now: datetime, *, due: datetime | None = None,
) -> bool:
    overlap = await previous_work_active(db, row)
    row.last_fire_at = now
    row.last_error = "上一次触发尚未结束" if overlap else None
    db.add(AgentScheduleOccurrence(
        occurrence_id=occurrence_id, schedule_id=row.schedule_id, scheduled_for=due or now,
        trigger="scheduled" if due else "manual",
        status="skipped" if overlap else "dispatching", error=row.last_error,
    ))
    await db.commit()
    return not overlap


async def run_now(db: AsyncSession, uid: str, schedule_id: str, key: UUID):
    """手动触发复用派发意图、互斥与补偿，不移动定时时钟。"""
    row = await get_schedule(db, uid, schedule_id, lock=True)
    occurrence_id = str(uuid5(UUID(row.schedule_id), f"manual:{key}"))
    if not await db.get(AgentScheduleOccurrence, occurrence_id):
        thread = await validate_target(db, row.thread_id, uid, row.model_spec)
        if thread.agent_id != row.agent_id:
            raise ValueError("会话的智能体已变更，请新建计划")
        now = datetime.now(UTC)
        if row.enabled and row.next_fire_at and _utc(row.next_fire_at) <= now:
            raise AgentRunConflictError("定时任务已到期，请等待调度后重试")
        if await _record_trigger(db, row, occurrence_id, now):
            try:
                await _dispatch(db, occurrence_id)
            except Exception:
                # 触发已持久化。与定时派发一样，后台扫描只重试仍处于 dispatching 的记录。
                logger.exception("手动触发暂未派发，交给后台恢复：occurrence_id=%s", occurrence_id)
                await db.rollback()
    rows = await occurrence_history(db, uid, schedule_id, limit=1, offset=0, occurrence_id=occurrence_id)
    if not rows:
        raise LookupError("计划不存在")
    return rows[0]


async def _dispatch(db: AsyncSession, occurrence_id: str, *, before: datetime | None = None) -> bool:
    locked = await lock_dispatch(db, occurrence_id, before=before)
    if locked is None:
        return False
    schedule, occurrence = locked
    try:
        user = await db.scalar(select(User).where(User.uid == schedule.uid, User.is_active.is_(True)))
        if user is None:
            raise LookupError("计划所属账号不可用")
        # 普通请求服务负责提交同一事务。若提交后投递中断，后续由原请求或 Run 恢复。
        schedule.last_request_id = occurrence_id
        schedule.last_error = None
        occurrence.status = "submitted"
        occurrence.error = None
        await submit_agent_run_request(
            db=db,
            current_user=user,
            request_input=SubmitAgentRunRequestInput(
                origin="schedule",
                thread_id=schedule.thread_id,
                agent_id=schedule.agent_id,
                query=schedule.query,
                model_spec=schedule.model_spec,
                request_metadata={"request_id": occurrence_id, "schedule_id": schedule.schedule_id},
            ),
        )
    except Exception as exc:
        await db.rollback()
        # 提交回执丢失、并发补偿、用户停用都会改变状态，重新锁定后仅处理尚未提交的意图。
        locked = await lock_dispatch(db, occurrence_id)
        if locked is None:
            return False
        schedule, occurrence = locked
        if isinstance(exc, (LookupError, ValueError, AgentRunConflictError)):
            occurrence.status = "failed"
            schedule.last_error = occurrence.error = str(exc)[:500]
            if isinstance(exc, LookupError):
                schedule.enabled = False
        else:
            # 给瞬时失败退避时间，避免总是占满按时间排序的一批恢复名额。
            occurrence.updated_at = datetime.now(UTC)
            occurrence.error = "暂时无法派发，等待重试"
            await db.commit()
            raise
        await db.commit()
    return True


async def fire_one(db: AsyncSession, now: datetime) -> bool:
    claimed = await _claim_due(db, now)
    if claimed is None:
        return False
    occurrence_id, submit = claimed
    if submit:
        await _dispatch(db, occurrence_id)
    return True


async def claim_and_dispatch_due_jobs(*, limit: int = 20) -> int:
    """批量领取到期计划，单条触发派发失败只留下该条意图。"""
    maker = get_session_maker()
    count = 0
    for _ in range(limit):
        async with maker() as db:
            claimed = await _claim_due(db, datetime.now(UTC))
            if claimed is None:
                break
            count += 1
            occurrence_id, submit = claimed
            if submit:
                try:
                    await _dispatch(db, occurrence_id)
                except Exception:
                    logger.exception("本次触发暂未派发，交给后台恢复：occurrence_id=%s", occurrence_id)
    return count


async def recover_scheduled_dispatches(*, limit: int = 100) -> int:
    """启动和定期扫描只补偿超出 30 秒仍未完成的派发。"""
    before = datetime.now(UTC) - timedelta(seconds=30)
    maker = get_session_maker()
    async with maker() as db:
        pending = await stale_dispatches(db, before, limit)
    count = failures = 0
    for occurrence_id in pending:
        try:
            async with maker() as db:
                if await _dispatch(db, occurrence_id, before=before):
                    count += 1
        except Exception:
            failures += 1
            logger.exception("定时触发补偿失败：occurrence_id=%s", occurrence_id)
    if failures:
        raise RuntimeError(f"{failures} 条定时触发等待后续补偿")
    return count
