from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import AgentInput, AgentRun, Attachment, User
from backend.services.agent_service.errors import AgentRunConflictError

from .agent_message_repository import AgentMessageRepository
from .message_attachment_repository import MessageAttachmentRepository

if TYPE_CHECKING:
    from backend.services.agent_service.execution.input_messages import AgentInputMsg


class AgentInputRepository:
    """AgentInput 基础持久化与查询；由 Service 在事务内调用，不提交事务。"""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def dispatched_input_ids(self, *, uid: str, thread_id: str, run_id: str) -> list[str]:
        """只返回本段实际接收的输入，排除同一轮次的其他执行段。"""
        result = await self.session.execute(
            select(AgentInput.request_id)
            .where(
                AgentInput.uid == uid,
                AgentInput.thread_id == thread_id,
                AgentInput.dispatched_run_id == run_id,
            )
            .order_by(AgentInput.queue_seq, AgentInput.created_at, AgentInput.request_id)
        )
        return list(result.scalars().all())

    async def get_by_id(self, request_id: str) -> AgentInput | None:
        result = await self.session.execute(
            select(AgentInput)
            .where(AgentInput.request_id == request_id)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def lock_by_id(self, request_id: str) -> AgentInput | None:
        result = await self.session.execute(
            select(AgentInput)
            .where(AgentInput.request_id == request_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def create(
        self,
        *,
        request_id: str,
        uid: str,
        thread_id: str,
        agent_id: str,
        message: AgentInputMsg,
        dispatch_policy: str,
        status: str,
        agent_request_config: dict[str, Any],
        queue_seq: int | None = None,
        error: str | None = None,
    ) -> AgentInput:
        now = datetime.now(UTC)
        request = AgentInput(
            request_id=request_id,
            uid=uid,
            thread_id=thread_id,
            agent_id=agent_id,
            content=message.content,
            image_content=message.image_content,
            message_type=message.msg_type,
            msg_metadata=message.msg_metadata,
            dispatch_policy=dispatch_policy,
            status=status,
            queue_seq=queue_seq,
            agent_request_config=dict(agent_request_config),
            error=error,
            created_at=now,
            updated_at=now,
        )
        self.session.add(request)
        await self.session.flush()
        return request

    async def load_attachments(self, item: AgentInput) -> list[Attachment]:
        """消费前按原始顺序复核文件归属，排队期间删除的附件使该输入失效。"""
        file_ids = (item.msg_metadata or {}).get("attachment_file_ids") or []
        if not file_ids:
            return []
        rows = await self.session.scalars(
            select(Attachment).join(User, User.id == Attachment.user_id)
            .where(User.uid == item.uid, Attachment.file_id.in_(file_ids), Attachment.deleted_at.is_(None))
            .with_for_update(of=Attachment)
        )
        by_id = {row.file_id: row for row in rows}
        if len(by_id) != len(file_ids):
            raise LookupError("附件不存在、已删除或不属于当前用户")
        return [by_id[file_id] for file_id in file_ids]

    async def consume(self, item: AgentInput, run: AgentRun, attachments: list[Attachment]) -> None:
        """在持有输入和会话锁的派发事务中写正式消息、附件引用与消费归属。"""
        if (
            item.status != "queued" or item.dispatched_run_id is not None
            or item.request_id != run.request_id or item.uid != run.uid
            or item.thread_id != run.thread_id or item.agent_id != run.agent_id
            or not run.turn_id or run.trigger_message_id is not None
        ):
            raise AgentRunConflictError("输入与当前执行段不匹配或已消费")
        if [row.file_id for row in attachments] != ((item.msg_metadata or {}).get("attachment_file_ids") or []):
            raise AgentRunConflictError("附件与原始输入不匹配")
        message = await AgentMessageRepository(self.session).create_agent_input_message(
            run=run, content=item.content, image_content=item.image_content,
            message_type=item.message_type, msg_metadata=item.msg_metadata,
        )
        await MessageAttachmentRepository(self.session).create_links(message_id=message.id, attachments=attachments)
        run.trigger_message_id = message.id
        item.status = "dispatched"
        item.dispatched_run_id = run.id
        item.dispatched_at = item.updated_at = datetime.now(UTC)
        await self.session.flush()
