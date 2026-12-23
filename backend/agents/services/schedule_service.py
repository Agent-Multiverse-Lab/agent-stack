"""调度计划与普通 Run 请求共用事务，提交后由既有派发流程入队。"""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4, uuid5

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.agents.repositories import AgentRepository, AgentSessionRepository
from backend.agents.services.request_service import SubmitAgentRunRequestInput, submit_agent_run_request
from backend.database.models import AgentSchedule, User
from backend.exception import AgentRunConflictError
from backend.model import get_enabled_model


class ScheduleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    thread_id: str = Field(min_length=1, max_length=64)
    query: str = Field(min_length=1, max_length=32000)
    model_spec: str | None = Field(default=None, min_length=1, max_length=512)
    start_at: AwareDatetime
    interval_minutes: int | None = Field(default=None, ge=1, le=525600, description="省略时仅执行一次")


def _utc(value: datetime) -> datetime:
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


def _next_fire(due: datetime, minutes: int | None, now: datetime) -> datetime | None:
    """保留原始相位。停机错过的多个周期合并为一次。"""
    if minutes is None:
        return None
    period = timedelta(minutes=minutes)
    return due + ((now - due) // period + 1) * period


async def create_schedule(db: AsyncSession, uid: str, data: ScheduleCreate) -> AgentSchedule:
    start = data.start_at.astimezone(UTC)
    if start <= datetime.now(UTC):
        raise ValueError("首次执行时间必须在未来")
    thread = await AgentSessionRepository(db).get_agent_session_by_thread_id_for_user(data.thread_id, uid)
    if thread is None:
        raise LookupError("会话不存在")
    if not await AgentRepository(db).get_by_slug_for_run_type(thread.agent_id, "chat"):
        raise LookupError("智能体不存在或已停用")
    model = data.model_spec or (thread.agent_session_metadata or {}).get("model_spec")
    await get_enabled_model(db, model, category="chat")
    row = AgentSchedule(
        schedule_id=uuid4().hex,
        uid=uid,
        thread_id=data.thread_id,
        agent_id=thread.agent_id,
        query=data.query,
        model_spec=data.model_spec,
        next_fire_at=start,
        interval_minutes=data.interval_minutes,
    )
    db.add(row)
    await db.commit()
    return row


async def list_schedules(db, uid, limit, offset):
    query = (
        select(AgentSchedule)
        .where(AgentSchedule.uid == uid)
        .order_by(AgentSchedule.created_at.desc(), AgentSchedule.schedule_id.desc())
    )
    return (await db.scalars(query.limit(limit).offset(offset))).all()


async def get_schedule(db, uid, schedule_id, *, lock=False):
    query = select(AgentSchedule).where(AgentSchedule.uid == uid, AgentSchedule.schedule_id == schedule_id)
    row = (await db.scalars(query.with_for_update() if lock else query)).one_or_none()
    if row is None:
        raise LookupError("计划不存在")
    return row


async def set_enabled(db, uid, schedule_id, enabled):
    row = await get_schedule(db, uid, schedule_id, lock=True)
    if enabled and row.next_fire_at is None:
        raise ValueError("一次性计划已结束")
    if enabled and not row.enabled:
        now = datetime.now(UTC)
        if _utc(row.next_fire_at) <= now:
            if not row.interval_minutes:
                raise ValueError("一次性计划已过期")
            row.next_fire_at = _next_fire(_utc(row.next_fire_at), row.interval_minutes, now)
    row.enabled = enabled
    await db.commit()
    return row


async def delete_schedule(db, uid, schedule_id):
    await db.delete(await get_schedule(db, uid, schedule_id, lock=True))
    await db.commit()


async def fire_one(db: AsyncSession, now: datetime) -> bool:
    query = (
        select(AgentSchedule)
        .where(AgentSchedule.enabled.is_(True), AgentSchedule.next_fire_at <= now)
        .order_by(AgentSchedule.next_fire_at, AgentSchedule.schedule_id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    row = (await db.scalars(query)).one_or_none()
    if row is None:
        return False

    schedule_id, uid, due = row.schedule_id, row.uid, _utc(row.next_fire_at)
    request_id = str(uuid5(UUID(schedule_id), due.isoformat()))
    next_fire = _next_fire(due, row.interval_minutes, now)
    try:
        user = (await db.scalars(select(User).where(User.uid == uid, User.is_active.is_(True)))).one_or_none()
        if not user:
            raise LookupError("计划所属账号不可用")
        # submit 在同一个会话中提交请求和计划推进。崩溃前两者同时回滚或同时持久化。
        row.last_fire_at, row.last_request_id, row.last_error = now, request_id, None
        row.next_fire_at, row.enabled = next_fire, next_fire is not None
        await submit_agent_run_request(
            db=db,
            current_user=user,
            request_input=SubmitAgentRunRequestInput(
                thread_id=row.thread_id,
                agent_id=row.agent_id,
                query=row.query,
                model_spec=row.model_spec,
                request_metadata={"request_id": request_id, "schedule_id": schedule_id},
            ),
        )
    except (LookupError, ValueError, AgentRunConflictError) as exc:
        await db.rollback()
        # 原会话锁已释放，避免覆盖另一调度器刚提交的触发或用户的暂停操作。
        current = (
            await db.scalars(
                select(AgentSchedule)
                .where(
                    AgentSchedule.schedule_id == schedule_id,
                    AgentSchedule.enabled.is_(True),
                    AgentSchedule.next_fire_at == due,
                )
                .with_for_update()
            )
        ).one_or_none()
        if current is not None:
            current.last_fire_at, current.last_error, current.last_request_id = now, str(exc)[:500], None
            current.next_fire_at = next_fire
            current.enabled = next_fire is not None and not isinstance(exc, LookupError)
            await db.commit()
    return True
