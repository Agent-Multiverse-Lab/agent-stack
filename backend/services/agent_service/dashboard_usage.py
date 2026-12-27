"""管理端用量聚合。只读取计数、日期、已报告的用量和工具标识。"""

from datetime import date, datetime, timedelta

from pydantic import BaseModel
from sqlalchemy import BigInteger, and_, case, cast, func, null, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import AUDIT_MESSAGE_TYPES, MODEL_AUDIT_MESSAGE_TYPE, TOOL_AUDIT_MESSAGE_TYPE, Agent, AgentSession, Message, User


class DailyUsage(BaseModel):
    date: date
    new_sessions: int = 0
    active_users: int = 0
    model_calls: int = 0
    reported_calls: int = 0
    total_tokens: int = 0
    tool_calls: int = 0


class ToolUsage(BaseModel):
    name: str
    calls: int
    successful_calls: int
    failed_calls: int


class ToolStats(BaseModel):
    total_calls: int
    successful_calls: int
    failed_calls: int
    top: list[ToolUsage]


class UsageStats(BaseModel):
    total_users: int
    new_users: int
    active_users: int
    total_sessions: int
    new_sessions: int
    messages: int
    model_calls: int
    reported_calls: int
    input_tokens: int
    output_tokens: int
    total_tokens: int
    daily: list[DailyUsage]
    tools: ToolStats


def _day(db: AsyncSession, timestamp):
    if db.get_bind().dialect.name == "postgresql":
        return func.date(func.timezone("UTC", timestamp))
    return func.date(timestamp)


def _messages(start: datetime, end: datetime, *columns):
    return (
        select(*columns)
        .select_from(Message)
        .join(AgentSession, AgentSession.id == Message.agent_session_id)
        .where(AgentSession.deleted_at.is_(None), Message.created_at >= start, Message.created_at < end)
    )


def _activity(db: AsyncSession, start: datetime, end: datetime):
    # 先按日期和用户压缩，再分别去重；一个用户跨天发言只计一次区间活跃。
    users = (
        _messages(
            start, end, _day(db, Message.created_at).label("day"), AgentSession.uid,
            func.count().label("messages"),
            func.count().filter(
                Message.role.in_(("user", "human")),
                ~AgentSession.uid.in_(select(User.uid).where(User.is_app_user.is_(True))),
            ).label("inputs"),
        )
        .where(
            Message.status == "completed",
            Message.role.in_(("user", "human", "assistant", "ai")),
            func.coalesce(Message.message_type, "text").not_in((*AUDIT_MESSAGE_TYPES, "agent_state")),
        )
        .group_by("day", AgentSession.uid)
        .cte()
    )
    active = func.count(users.c.uid.distinct()).filter(users.c.inputs > 0)
    messages = func.sum(users.c.messages)
    return select(users.c.day, active, messages).group_by(users.c.day).union_all(select(null(), active, messages))


def _model_usage(db: AsyncSession, start: datetime, end: datetime):
    # 对账后的审计行会变成普通 text。与轮次统计相同，同一 Run 的同一操作只计最新一行。
    latest = (
        _messages(start, end, func.max(Message.id).label("id"))
        .where(
            Message.role.in_(("ai", "assistant")),
            (Message.message_type == MODEL_AUDIT_MESSAGE_TYPE) | ((Message.message_type == "text") & Message.operation_id.is_not(None)),
        )
        .group_by(
            Message.agent_session_id, Message.agent_run_id, Message.operation_id,
            case((Message.operation_id.is_(None), Message.id)),
        )
        .subquery()
    )
    keys = ("input_tokens", "output_tokens", "total_tokens")
    values = [Message.usage[key].as_string() for key in keys]
    if db.get_bind().dialect.name == "postgresql":
        # 缺失、字符串、布尔、浮点、负值和超长数字都不能作为可靠用量，也不能直接 CAST。
        checks = [
            (func.json_typeof(Message.usage[key]) == "number") & value.regexp_match("^[0-9]{1,15}$")
            for key, value in zip(keys, values, strict=True)
        ]
    else:
        checks = [
            (func.json_type(Message.usage, f"$.{key}") == "integer") & value.between(0, 10**15 - 1)
            for key, value in zip(keys, values, strict=True)
        ]
    reported = and_(Message.execution_status == "completed", Message.operation_id != "", *checks)
    return (
        select(
            _day(db, Message.created_at).label("day"), func.count(), func.count().filter(reported),
            *(func.sum(case((reported, cast(value, BigInteger)), else_=0)) for value in values),
        )
        .join(latest, Message.id == latest.c.id)
        .group_by("day")
    )


def _tool_usage(db: AsyncSession, start: datetime, end: datetime):
    # 仅已开始的审计行证明工具实际执行过。排除中间件直接返回的结果与 checkpoint 重复投影。
    name = Message.msg_metadata["tool_name"].as_string()
    identifier = case((name.regexp_match("^[A-Za-z0-9_][A-Za-z0-9_.:-]{0,127}$"), name), else_="unknown")
    counts = (
        _messages(
            start, end, _day(db, Message.created_at).label("day"), identifier.label("name"),
            func.count().label("calls"),
            func.count().filter(Message.execution_status == "completed").label("successful"),
            func.count().filter(Message.execution_status == "failed").label("failed"),
        )
        .where(Message.message_type == TOOL_AUDIT_MESSAGE_TYPE, Message.started_at.is_not(None))
        .group_by("day", "name")
        .cte()
    )
    totals = [func.sum(column).label(column.key) for column in (counts.c.calls, counts.c.successful, counts.c.failed)]
    top = (
        select(counts.c.name, *totals)
        .group_by(counts.c.name)
        .order_by(totals[0].desc(), counts.c.name)
        .limit(10)
        .subquery()
    )
    return select(counts.c.day, null(), *totals).group_by(counts.c.day).union_all(select(null(), top))


async def usage_stats(db: AsyncSession, start: datetime, end: datetime) -> UsageStats:
    """汇总 UTC 半开区间 [start, end)，调用方传入两个午夜。"""
    days = (end - start).days
    if not 1 <= days <= 90:
        raise ValueError("统计范围须为 1 至 90 天")
    dates = [(start + timedelta(days=i)).date() for i in range(days)]
    daily = {day.isoformat(): DailyUsage(date=day) for day in dates}
    created = User.created_at
    total_users, new_users = (await db.execute(
        select(func.count(User.id), func.count().filter(created >= start, created < end)).where(User.is_app_user.is_(False))
    )).one()

    created = AgentSession.created_at
    day = case(((created >= start) & (created < end), _day(db, created))).label("day")
    total_sessions = 0
    for key, sessions in await db.execute(select(day, func.count()).where(AgentSession.deleted_at.is_(None)).group_by("day")):
        total_sessions += sessions
        if key is not None:
            daily[str(key)].new_sessions = sessions

    active_users = messages = 0
    for key, active, count in await db.execute(_activity(db, start, end)):
        if key is None:
            active_users, messages = active, count or 0
        else:
            daily[str(key)].active_users = active

    input_tokens = output_tokens = 0
    for key, calls, reported, inputs, outputs, total in await db.execute(_model_usage(db, start, end)):
        point = daily[str(key)]
        point.model_calls, point.reported_calls, point.total_tokens = calls, reported, int(total)
        input_tokens += int(inputs)
        output_tokens += int(outputs)

    tools = ToolStats(total_calls=0, successful_calls=0, failed_calls=0, top=[])
    for key, name, calls, successful, failed in await db.execute(_tool_usage(db, start, end)):
        if key is None:
            tools.top.append(ToolUsage(name=name, calls=calls, successful_calls=successful, failed_calls=failed))
        else:
            daily[str(key)].tool_calls = int(calls)
            tools.total_calls += int(calls)
            tools.successful_calls += int(successful)
            tools.failed_calls += int(failed)
    tools.top.sort(key=lambda item: (-item.calls, item.name))

    points = list(daily.values())
    return UsageStats(
        total_users=total_users, new_users=new_users, active_users=active_users, messages=messages,
        total_sessions=total_sessions, new_sessions=sum(point.new_sessions for point in points),
        model_calls=sum(point.model_calls for point in points), reported_calls=sum(point.reported_calls for point in points),
        input_tokens=input_tokens, output_tokens=output_tokens, total_tokens=sum(point.total_tokens for point in points),
        daily=points, tools=tools,
    )


class AgentSessions(BaseModel):
    name: str | None
    sessions: int


async def agent_sessions(db: AsyncSession, start: datetime, end: datetime) -> list[AgentSessions]:
    """按当前绑定的智能体聚合，已移除的角色合并计数，不回传会话标识。"""
    count = func.count()
    statement = (
        select(Agent.name, count)
        .select_from(AgentSession)
        .outerjoin(Agent, AgentSession.agent_id == Agent.slug)
        .where(AgentSession.deleted_at.is_(None), AgentSession.created_at >= start, AgentSession.created_at < end)
        .group_by(Agent.slug, Agent.name)
        .order_by(count.desc(), Agent.slug)
        .limit(8)
    )
    return [AgentSessions(name=name, sessions=n) for name, n in await db.execute(statement)]
