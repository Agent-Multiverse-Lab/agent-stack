"""主会话历史查询，搜索、定位与工具详情共用消息可见范围。"""

from datetime import UTC, datetime

from sqlalchemy import and_, case, func, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import AgentRun, AgentRunExecution, AgentSession, Message, ToolCall
from backend.services.agent_service.base_context import BaseContext
from backend.services.agent_service.repositories.agent_session_repository import AgentSessionRepository

_SUMMARY_TOOLS = ("calculator", "web_search", "web_fetch")
_SUMMARY_STATUSES = ("success", "completed", "error", "failed", "cancelled", "interrupted", "stopped", "pending")


class ThreadMessagesRepository:
    def __init__(self, db: AsyncSession, uid: str):
        self.db = db
        self.visible = AgentSessionRepository.visible_root(uid)

    async def active_caller(self, context: BaseContext) -> bool:
        """只允许持有本人顶层会话当前执行租约的 Worker 查询。"""
        now = datetime.now(UTC)
        return bool(await self.db.scalar(
            select(AgentSession.id)
            .join(AgentRun, AgentRun.agent_session_id == AgentSession.id)
            .join(AgentRunExecution, AgentRunExecution.run_id == AgentRun.id)
            .where(
                self.visible, AgentSession.thread_id == context.thread_id, AgentSession.cooperation_stopped.is_(False),
                AgentRun.id == context.run_id, AgentRun.uid == context.uid, AgentRun.thread_id == context.thread_id,
                AgentRun.agent_id == AgentSession.agent_id, AgentRun.agent_status == "running", AgentRun.run_type.in_(("chat", "resume")),
                AgentRun.request_id == context.request_id, AgentRun.worker_id == context.worker_id,
                AgentRun.lease_expires_at > now, AgentRunExecution.worker_id == context.worker_id,
                AgentRunExecution.finished_at.is_(None), AgentRunExecution.status == "running",
                AgentRunExecution.lease_expires_at > now,
            )
        ))

    def _messages(self, *, include_tools: bool = False):
        # 与会话页一致，晋升的排队消息按实际执行时间排列。
        history_time = func.coalesce(AgentRun.created_at, Message.created_at).label("history_time")
        # 调用行的模型正文也可能含参数。搜索与默认读取只允许无调用的普通消息。
        has_calls = Message.tool_calls.any()
        visible = and_(~has_calls, Message.content != "")
        content = Message.content
        if include_tools:
            # 同一消息可能并行调用多个工具，混有任一非白名单调用时整行不可见。
            visible = or_(visible, and_(
                Message.role.in_(("assistant", "ai")), has_calls,
                ~Message.tool_calls.any(ToolCall.tool_name.not_in(_SUMMARY_TOOLS)),
            ))
            content = case((has_calls, ""), else_=Message.content).label("content")
        return (
            select(AgentSession.thread_id, AgentSession.title, Message.id, Message.role, content, history_time)
            .join(AgentSession, AgentSession.id == Message.agent_session_id)
            .outerjoin(AgentRun, and_(AgentRun.id == Message.agent_run_id, AgentRun.agent_session_id == AgentSession.id))
            .where(
                self.visible, Message.status == "completed",
                Message.role.in_(("user", "assistant", "ai")),
                func.coalesce(Message.message_type, "text").in_(("text", "multimodal")),
                or_(Message.execution_status.is_(None), Message.execution_status == "completed"), visible,
            )
        )

    async def search(self, query: str, limit: int):
        """按字面量匹配正文，避免把用户输入解释成 LIKE 通配符。"""
        statement = self._messages().where(Message.content.icontains(query, autoescape=True))
        return (await self.db.execute(
            statement.order_by(statement.selected_columns.history_time.desc(), Message.id.desc()).limit(limit)
        )).all()

    async def read(self, thread_id: str, message_id: int | None, limit: int, include_tools: bool):
        """按正序返回最新窗口或包含锚点的前后窗口。"""
        title = await self.db.scalar(select(AgentSession.title).where(self.visible, AgentSession.thread_id == thread_id))
        if title is None:
            raise ValueError("历史会话不存在或不可见")

        statement = self._messages(include_tools=include_tools).where(AgentSession.thread_id == thread_id)
        time = statement.selected_columns.history_time
        latest = statement.order_by(time.desc(), Message.id.desc())
        if message_id is None:
            rows = (await self.db.execute(latest.limit(limit))).all()
            return title, list(reversed(rows))

        # 在数据库中比较原始时间，避免游标往返后精度变化导致同一秒内的消息越过锚点。
        anchor_time = statement.with_only_columns(time).where(Message.id == message_id).correlate(None).scalar_subquery()
        anchor = tuple_(anchor_time, message_id)
        key = tuple_(time, Message.id)
        before = (await self.db.execute(
            latest.where(key <= anchor).limit((limit + 1) // 2)
        )).all()
        if not before or before[0].id != message_id:
            raise ValueError("历史消息不存在或不属于该会话")
        rows = list(reversed(before))
        if len(rows) < limit:
            rows.extend((await self.db.execute(
                statement.where(key > anchor).order_by(time, Message.id).limit(limit - len(rows))
            )).all())
        return title, rows

    async def tools(self, thread_id: str, message_ids: list[int], limit: int):
        """仅在查询中投影白名单名称和固定状态，不加载调用标识、参数、错误或输出。"""
        status = case((ToolCall.status.in_(_SUMMARY_STATUSES), ToolCall.status), else_="unknown")
        return (await self.db.execute(
            select(ToolCall.tool_name.label("name"), status.label("status"))
            .join(Message, Message.id == ToolCall.message_id)
            .join(AgentSession, AgentSession.id == Message.agent_session_id)
            .where(
                self.visible, AgentSession.thread_id == thread_id, Message.id.in_(message_ids),
                Message.role.in_(("assistant", "ai")),
                ToolCall.tool_name.in_(_SUMMARY_TOOLS),
            )
            .order_by(ToolCall.id).limit(limit)
        )).all()
