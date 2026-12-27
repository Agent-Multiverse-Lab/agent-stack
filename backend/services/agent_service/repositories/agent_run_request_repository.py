from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import AgentRunRequest


class AgentRunRequestRepository:
    """AgentRunRequest 基础持久化与查询；由 Service 在事务内调用，不提交事务。"""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def dispatched_input_ids(self, *, uid: str, thread_id: str, run_id: str) -> list[str]:
        """只返回本段实际接收的输入，排除同一轮次的其他执行段。"""
        result = await self.session.execute(
            select(AgentRunRequest.request_id)
            .where(
                AgentRunRequest.uid == uid,
                AgentRunRequest.thread_id == thread_id,
                AgentRunRequest.dispatched_run_id == run_id,
            )
            .order_by(AgentRunRequest.queue_seq, AgentRunRequest.created_at, AgentRunRequest.request_id)
        )
        return list(result.scalars().all())

    async def get_run_request_by_request_id(self, request_id: str) -> AgentRunRequest | None:
        result = await self.session.execute(
            select(AgentRunRequest)
            .where(AgentRunRequest.request_id == request_id)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def lock_run_request_by_request_id(self, request_id: str) -> AgentRunRequest | None:
        result = await self.session.execute(
            select(AgentRunRequest)
            .where(AgentRunRequest.request_id == request_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def create_agent_run_request(
        self,
        *,
        request_id: str,
        uid: str,
        thread_id: str,
        agent_id: str,
        trigger_message_id: int,
        dispatch_policy: str,
        status: str,
        agent_request_config: dict[str, Any],
        queue_seq: int | None = None,
        dispatched_run_id: str | None = None,
        dispatched_at: datetime | None = None,
        error: str | None = None,
    ) -> AgentRunRequest:
        now = datetime.now(UTC)
        request = AgentRunRequest(
            request_id=request_id,
            uid=uid,
            thread_id=thread_id,
            agent_id=agent_id,
            trigger_message_id=trigger_message_id,
            dispatch_policy=dispatch_policy,
            status=status,
            queue_seq=queue_seq,
            agent_request_config=dict(agent_request_config),
            dispatched_run_id=dispatched_run_id,
            dispatched_at=dispatched_at,
            error=error,
            created_at=now,
            updated_at=now,
        )
        self.session.add(request)
        await self.session.flush()
        return request
