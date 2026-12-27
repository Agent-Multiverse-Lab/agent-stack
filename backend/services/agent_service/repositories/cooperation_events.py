"""按用户提交顺序保存协作事件和定向消息。"""

from sqlalchemy import or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import AgentRun, AgentSession, CooperationEvent
from backend.services.agent_service.receipts import intent_hash
from backend.services.agent_service.repositories.agent_session_repository import AgentSessionRepository


class CooperationEventRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def append(
        self, run: AgentRun, *, status: str | None = None, target: AgentSession | None = None,
        content: str | None = None, tool_call_id: str | None = None,
    ) -> CooperationEvent:
        """同一工具调用可跨恢复段重放。用户锁避免游标越过分配了 ID 但尚未提交的事件。"""
        if not run.turn_id:
            raise ValueError("协作事件缺少来源轮次")
        if target is not None and (target.uid != run.uid or target.deleted_at is not None):
            raise ValueError("目标会话不可用")
        recipient = target.thread_id if target else None
        kind = "message" if target else "turn_status"
        key = intent_hash(
            {"turn_id": run.turn_id, "tool_call_id": tool_call_id}
            if target else {"run_id": run.id, "status": status}
        )
        if self.db.get_bind().dialect.name == "postgresql":
            await self.db.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))").bindparams(
                    key=f"cooperation-events:{run.uid}"
                )
            )
        previous = await self.db.scalar(select(CooperationEvent).where(
            CooperationEvent.uid == run.uid,
            CooperationEvent.sender_thread_id == run.thread_id,
            CooperationEvent.event_key == key,
        ))
        if previous:
            if (previous.recipient_thread_id, previous.content) != (recipient, content):
                raise ValueError("同一工具调用不能更换消息内容或接收者")
            return previous
        event = CooperationEvent(
            uid=run.uid, sender_thread_id=run.thread_id, recipient_thread_id=recipient, run_id=run.id,
            turn_id=run.turn_id, kind=kind, event_key=key, content=content, status=status,
        )
        self.db.add(event)
        await self.db.flush()
        return event

    async def read(
        self, member: AgentSession, *, after: int, targets: list[str] | None = None,
    ) -> list[CooperationEvent]:
        """默认只消费发给本人的消息。指定目标时也返回其公开轮次状态。"""
        event = CooperationEvent
        query = select(event).where(event.uid == member.uid, event.id > after)
        if targets is None:
            query = query.where(event.recipient_thread_id == member.thread_id)
        else:
            sessions = AgentSessionRepository.accessible_sessions(str(member.uid))
            active = (await self.db.execute(
                sessions.with_only_columns(AgentSession.thread_id).where(AgentSession.thread_id.in_(targets))
            )).scalars().all()
            if set(active) != set(targets) or member.thread_id in targets:
                raise ValueError("协作等待目标不可用")
            query = query.where(
                event.sender_thread_id.in_(targets),
                or_(event.kind == "turn_status", event.recipient_thread_id == member.thread_id),
            )
        return list((await self.db.execute(query.order_by(event.id).limit(100))).scalars())
