from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.infrastructure.database.models import AgentRunRequest
from backend.services.agent_service.repositories.agent_message_repository import AgentMessageRepository

_QUEUE_ORDER = (
    case((AgentRunRequest.dispatch_policy == "steer", 0), else_=1),
    AgentRunRequest.queue_seq.asc(),
    AgentRunRequest.created_at.asc(),
)


class AgentRunRequestQueueRepository:
    """请求等待队列及 AgentRunRequest 向 AgentRun 转换持久化；由持会话锁的 Service 调用。"""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_next_queue_seq(self, thread_id: str) -> int:
        result = await self.session.execute(
            select(func.max(AgentRunRequest.queue_seq)).where(
                AgentRunRequest.thread_id == thread_id,
            )
        )
        return int(result.scalar() or 0) + 1

    async def list_queued_for_thread(
        self, thread_id: str, *, uid: str
    ) -> list[AgentRunRequest]:
        result = await self.session.execute(
            select(AgentRunRequest)
            .where(
                AgentRunRequest.thread_id == thread_id,
                AgentRunRequest.uid == uid,
                AgentRunRequest.status == "queued",
            )
            .options(selectinload(AgentRunRequest.trigger_message))
            .order_by(*_QUEUE_ORDER)
            .execution_options(populate_existing=True)
        )
        return list(result.scalars().all())

    async def get_queue_position_for(self, request: AgentRunRequest) -> int:
        """用单条 COUNT(*) 计算已加载请求在等待区中的 1-based 位置；非 queued 返回 0。"""
        if str(request.status) != "queued":
            return 0
        if str(request.dispatch_policy) == "steer":
            return 1

        ahead_conditions = [AgentRunRequest.dispatch_policy == "steer"]
        if request.queue_seq is not None:
            ahead_conditions.append(
                and_(
                    AgentRunRequest.dispatch_policy != "steer",
                    or_(
                        AgentRunRequest.queue_seq < int(request.queue_seq),
                        and_(
                            AgentRunRequest.queue_seq == int(request.queue_seq),
                            AgentRunRequest.created_at < request.created_at,
                        ),
                    ),
                )
            )
        else:
            ahead_conditions.append(
                and_(
                    AgentRunRequest.dispatch_policy != "steer",
                    AgentRunRequest.created_at < request.created_at,
                )
            )
        result = await self.session.execute(
            select(func.count())
            .select_from(AgentRunRequest)
            .where(
                AgentRunRequest.thread_id == request.thread_id,
                AgentRunRequest.uid == request.uid,
                AgentRunRequest.status == "queued",
                or_(*ahead_conditions),
            )
        )
        return int(result.scalar_one()) + 1

    async def get_queue_position(
        self, thread_id: str, request_id: str, *, uid: str
    ) -> int:
        result = await self.session.execute(
            select(AgentRunRequest)
            .where(
                AgentRunRequest.request_id == request_id,
                AgentRunRequest.thread_id == thread_id,
                AgentRunRequest.uid == uid,
            )
            .execution_options(populate_existing=True)
        )
        request = result.scalar_one_or_none()
        if request is None:
            return 0
        return await self.get_queue_position_for(request)

    async def get_pending_steer_for_thread(
        self, thread_id: str, *, uid: str | None = None
    ) -> AgentRunRequest | None:
        statement = select(AgentRunRequest).where(
            AgentRunRequest.thread_id == thread_id,
            AgentRunRequest.status == "queued",
            AgentRunRequest.dispatch_policy == "steer",
        )
        if uid is not None:
            statement = statement.where(AgentRunRequest.uid == uid)
        result = await self.session.execute(
            statement.limit(1).execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def has_queued_steer_for_thread(self, thread_id: str) -> bool:
        return (await self.get_pending_steer_for_thread(thread_id)) is not None

    async def peek_queue_head_for_thread(
        self, thread_id: str, *, for_update: bool = False
    ) -> AgentRunRequest | None:
        statement = (
            select(AgentRunRequest)
            .where(
                AgentRunRequest.thread_id == thread_id,
                AgentRunRequest.status == "queued",
            )
            .order_by(*_QUEUE_ORDER)
            .limit(1)
            .execution_options(populate_existing=True)
        )
        if for_update:
            statement = statement.with_for_update()
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def pop_next_queued_for_thread(
        self, thread_id: str
    ) -> AgentRunRequest | None:
        return await self.peek_queue_head_for_thread(thread_id, for_update=True)

    async def list_threads_with_queued_requests(self) -> list[str]:
        result = await self.session.execute(
            select(AgentRunRequest.thread_id)
            .where(AgentRunRequest.status == "queued")
            .distinct()
        )
        return sorted(str(thread_id) for thread_id in result.scalars().all())

    async def _lock_queued_request(
        self, request_id: str, *, uid: str | None = None
    ) -> AgentRunRequest | None:
        statement = select(AgentRunRequest).where(
            AgentRunRequest.request_id == request_id,
            AgentRunRequest.status == "queued",
        )
        if uid is not None:
            statement = statement.where(AgentRunRequest.uid == uid)
        result = await self.session.execute(
            statement.with_for_update().execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def upgrade_queued_to_steer(
        self, request_id: str, *, uid: str
    ) -> AgentRunRequest | None:
        request = await self._lock_queued_request(request_id, uid=uid)
        if request is None:
            return None
        request.dispatch_policy = "steer"
        request.updated_at = datetime.now(UTC)
        await self.session.flush()
        return request

    async def mark_dispatched(
        self,
        request_id: str,
        *,
        run_id: str | None = None,
        now: datetime | None = None,
    ) -> None:
        current_time = now or datetime.now(UTC)
        values: dict[str, Any] = {
            "status": "dispatched",
            "dispatched_at": current_time,
            "updated_at": current_time,
        }
        if run_id is not None:
            values["dispatched_run_id"] = run_id
        await self.session.execute(
            update(AgentRunRequest)
            .where(
                AgentRunRequest.request_id == request_id,
                AgentRunRequest.status.in_(("queued", "dispatched")),
            )
            .values(**values)
        )
        await self.session.flush()

    async def mark_failed(
        self,
        request_id: str,
        *,
        error: str,
        now: datetime | None = None,
    ) -> AgentRunRequest | None:
        """将队头毒丸请求及未绑定输入消息收敛为 failed 终态。"""
        request = await self._lock_queued_request(request_id)
        if request is None:
            return None
        current_time = now or datetime.now(UTC)
        request.status = "failed"
        request.error = error
        request.updated_at = current_time
        await self.session.flush()
        await AgentMessageRepository(self.session).mark_queued_input_message_status(
            int(request.trigger_message_id), status="failed"
        )
        return request

    async def mark_rejected(
        self,
        request_id: str,
        *,
        error: str | None = None,
        now: datetime | None = None,
    ) -> AgentRunRequest | None:
        """将无法立即派发的 reject 请求及未绑定输入消息收敛为 rejected 终态。"""
        request = await self._lock_queued_request(request_id)
        if request is None:
            return None
        current_time = now or datetime.now(UTC)
        request.status = "rejected"
        request.agent_request_config = {}
        request.error = error
        request.updated_at = current_time
        await self.session.flush()
        await AgentMessageRepository(self.session).mark_queued_input_message_status(
            int(request.trigger_message_id), status="rejected"
        )
        return request

    async def cancel_queued_request(
        self, request_id: str, *, uid: str
    ) -> AgentRunRequest | None:
        request = await self._lock_queued_request(request_id, uid=uid)
        if request is None:
            return None
        request.status = "cancelled"
        request.updated_at = datetime.now(UTC)
        await self.session.flush()
        await AgentMessageRepository(self.session).cancel_queued_input_message(
            int(request.trigger_message_id)
        )
        return request

    async def cancel_all_queued_for_thread(
        self, thread_id: str, *, uid: str
    ) -> int:
        """软删除会话时同步软取消遗留的 queued 请求及未绑定输入消息。"""
        result = await self.session.execute(
            select(AgentRunRequest)
            .where(
                AgentRunRequest.thread_id == thread_id,
                AgentRunRequest.uid == uid,
                AgentRunRequest.status == "queued",
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        queued = list(result.scalars().all())
        if not queued:
            return 0
        now = datetime.now(UTC)
        message_ids: list[int] = []
        for item in queued:
            item.status = "cancelled"
            item.updated_at = now
            message_ids.append(int(item.trigger_message_id))
        await self.session.flush()
        await AgentMessageRepository(self.session).cancel_queued_input_messages(message_ids)
        return len(queued)
