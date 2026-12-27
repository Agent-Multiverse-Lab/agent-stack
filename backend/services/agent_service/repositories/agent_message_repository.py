"""正式消息、等待输入、执行状态与工具调用的持久化。"""

from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.infrastructure.database.models import AUDIT_MESSAGE_TYPES, AgentRun, AgentSession, Message, ToolCall
from backend.services.agent_service.errors import AgentRunConflictError
from backend.services.agent_service.repositories.agent_session_repository import AgentSessionRepository


class AgentMessageRepository:
    """所有消息写入都使用调用者持有的数据库会话。"""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def count_daily_activity(self, *, uid: str, days: int, as_of: datetime) -> dict[date, int]:
        """按上海日历日统计本人未删除会话的消息行，保留模型和工具审计，排除任务快照。"""
        shanghai = ZoneInfo("Asia/Shanghai")
        first = as_of.astimezone(shanghai).date() - timedelta(days=days - 1)
        start = datetime.combine(first, time.min, tzinfo=shanghai).astimezone(UTC)
        if self.session.get_bind().dialect.name == "sqlite":
            day = func.date(Message.created_at, "+8 hours")
        else:
            day = func.date(func.timezone(shanghai.key, Message.created_at))

        rows = await self.session.execute(
            select(day, func.count(Message.id))
            .join(AgentSession, Message.agent_session_id == AgentSession.id)
            .where(
                AgentSession.uid == uid,
                AgentSession.deleted_at.is_(None),
                Message.created_at >= start,
                Message.created_at < as_of,
                Message.role.in_(("user", "ai", "assistant", "tool")),
                Message.message_type.is_distinct_from("agent_state"),
            )
            .group_by(day)
        )
        counts = {str(day): count for day, count in rows}
        dates = (first + timedelta(days=offset) for offset in range(days))
        return {day: counts.get(day.isoformat(), 0) for day in dates}

    async def list_messages(
        self,
        *,
        agent_session_id: int,
        limit: int,
        before_message_id: int | None = None,
        turn_id: str | None = None,
    ) -> list[Message]:
        """按 Run 接收顺序分页，晋升的旧 Message 随新 Run 出现在历史末尾。"""
        history_time = func.coalesce(AgentRun.created_at, Message.created_at)
        statement = select(Message).outerjoin(AgentRun, AgentRun.id == Message.agent_run_id).where(
            Message.agent_session_id == agent_session_id,
            Message.status.not_in(("queued", "cancelled", "rejected", "failed")),
            # 已结束的审计操作也是执行过程；running 行仍由 SSE 恢复。
            or_(
                func.coalesce(Message.message_type, "text").not_in(AUDIT_MESSAGE_TYPES),
                Message.execution_status != "running",
            ),
        )
        if turn_id is not None:
            statement = statement.where(AgentRun.turn_id == turn_id, AgentRun.agent_session_id == agent_session_id)
        if before_message_id is not None:
            cursor = await self.session.scalar(
                statement.with_only_columns(history_time, maintain_column_froms=True).where(Message.id == before_message_id)
            )
            if cursor is None:
                raise ValueError("消息游标不属于当前会话或轮次")
            statement = statement.where(or_(history_time < cursor, and_(history_time == cursor, Message.id < before_message_id)))

        result = await self.session.execute(
            statement.options(selectinload(Message.tool_calls))
            .order_by(history_time.desc(), Message.id.desc()).limit(limit)
        )
        return list(result.scalars().all())

    async def list_tool_audit_ids(self, *, agent_session_id: int) -> set[str]:
        """用于去重 checkpoint ToolCall 与生命周期审计的同一次调用。"""
        result = await self.session.execute(select(Message.operation_id).where(
            Message.agent_session_id == agent_session_id,
            Message.message_type == "tool_audit",
        ))
        return set(result.scalars().all())

    async def save_agent_state(self, *, run: AgentRun, state: dict) -> Message | None:
        """每个 Run 保留一条最新任务状态，空列表也会覆盖已有状态。"""
        result = await self.session.execute(select(Message).where(
            Message.agent_run_id == run.id,
            Message.message_type == "agent_state",
        ))
        message = result.scalar_one_or_none()
        if message is not None:
            message.msg_metadata = {"agent_state": state}
            await self.session.flush()
            return message
        if not state.get("agent_todo"):
            return None
        return await self._create_message(
            agent_session_id=run.agent_session_id,
            agent_run_id=run.id,
            role="ai",
            content="",
            message_type="agent_state",
            msg_metadata={"agent_state": state},
        )

    async def create_agent_input_message(
        self,
        *,
        agent_session_id: int | str,
        content: str,
        image_content: str | None = None,
        message_type: str = "text",
        request_id: str | None = None,
        msg_metadata: dict | None = None,
    ) -> Message:
        """创建用户输入消息。"""
        return await self._create_message(
            agent_session_id=agent_session_id,
            role="user",
            content=content,
            image_content=image_content,
            message_type=message_type,
            request_id=request_id,
            msg_metadata=msg_metadata,
        )

    async def promote_queued_input_message(self, run: AgentRun) -> None:
        """只能消费本会话中尚未绑定执行段的排队输入。"""
        message = await self.session.get(Message, run.trigger_message_id)
        if (
            message is None or message.agent_session_id != run.agent_session_id
            or message.status != "queued" or message.agent_run_id is not None or message.role != "user"
        ):
            raise AgentRunConflictError("排队输入不属于当前会话或已消费")
        message.sequence = await self.next_sequence(message.agent_session_id)
        message.status = "completed"
        message.agent_run_id = run.id
        await self.session.flush()

    async def cancel_queued_input_message(self, message_id: int) -> None:
        await self.session.execute(
            update(Message)
            .where(
                Message.id == message_id,
                Message.status == "queued",
                Message.agent_run_id.is_(None),
            )
            .values(status="cancelled")
        )
        await self.session.flush()

    async def mark_queued_input_message_status(
        self, message_id: int, *, status: str
    ) -> None:
        """将尚未绑定 Run 的排队输入消息收敛为 failed/rejected/cancelled。"""
        if status not in {"cancelled", "rejected", "failed"}:
            raise ValueError(f"不支持的未派发输入消息终态：{status}")
        await self.session.execute(
            update(Message)
            .where(
                Message.id == message_id,
                Message.status == "queued",
                Message.agent_run_id.is_(None),
            )
            .values(status=status)
        )
        await self.session.flush()

    async def cancel_queued_input_messages(self, message_ids: Sequence[int]) -> None:
        """批量软取消尚未绑定 Run 的排队输入消息。"""
        if not message_ids:
            return
        await self.session.execute(
            update(Message)
            .where(
                Message.id.in_(message_ids),
                Message.status == "queued",
                Message.agent_run_id.is_(None),
            )
            .values(status="cancelled")
        )
        await self.session.flush()

    async def bind_input_message_to_run(self, run: AgentRun) -> None:
        """在 Run 创建事务内关联已接收的输入消息。"""
        await self.session.execute(
            update(Message)
            .where(
                Message.id == run.trigger_message_id,
                Message.agent_session_id == run.agent_session_id,
            )
            .values(agent_run_id=run.id)
        )
        await self.session.flush()

    async def create_agent_output_message(
        self,
        *,
        agent_session_id: int | str,
        agent_run_id: str,
        content: str,
    ) -> Message:
        """创建 Agent 输出消息。"""
        return await self._create_message(
            agent_session_id=agent_session_id,
            agent_run_id=agent_run_id,
            role="assistant",
            content=content,
        )

    async def add_message_by_thread_id(
        self,
        *,
        thread_id: str,
        user_id: str,
        content: str,
        role: str,
        agent_run_id: str | None = None,
        request_id: str | None = None,
        image_content: str | None = None,
        message_type: str = "text",
        status: str = "completed",
        commit: bool = False,
        msg_metadata: dict | None = None,
    ) -> Message:
        """按用户和 Thread ID 添加消息，透传全部可写业务字段。"""
        agent_session = await AgentSessionRepository(self.session).get_agent_session_by_thread_id_for_user(
            thread_id=thread_id,
            user_id=user_id,
        )
        if agent_session is None:
            raise LookupError("当前会话不存在或已删除")

        return await self._create_message(
            agent_session_id=int(agent_session.id),
            agent_run_id=agent_run_id,
            role=role,
            content=content,
            request_id=request_id,
            image_content=image_content,
            message_type=message_type,
            status=status,
            started_at=datetime.now(UTC),
            execution_status="completed",
            commit=commit,
            msg_metadata=msg_metadata,
        )

    async def get_message_by_langgraph_id(
        self,
        *,
        thread_id: str,
        user_id: str,
        langgraph_message_id: str,
    ) -> Message | None:
        result = await self.session.execute(
            select(Message)
            .join(AgentSession, AgentSession.id == Message.agent_session_id)
            .where(
                AgentSession.thread_id == thread_id,
                AgentSession.uid == user_id,
                AgentSession.deleted_at.is_(None),
                Message.msg_metadata["langgraph_message_id"].as_string()
                == langgraph_message_id,
            )
        )
        return result.scalar_one_or_none()

    async def add_tool_call(
        self,
        *,
        message_id: int,
        tool_call_id: str,
        tool_name: str,
        tool_arguments: dict,
        status: str
    ) -> ToolCall:
        """为 Assistant Message 创建工具调用。"""
        if tool_call_id:
            result = await self.session.execute(
                select(ToolCall).where(ToolCall.tool_call_id == tool_call_id)
            )
            existing = result.scalar_one_or_none()
            if existing is not None:
                return existing

        tool_call = ToolCall(
            message_id=message_id,
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            tool_arguments=dict(tool_arguments),
            status=status
        )
        self.session.add(tool_call)
        await self.session.flush()
        return tool_call

    async def update_tool_call(
        self,
        *,
        tool_call_id: str,
        tool_result: str,
        status: str,
    ) -> ToolCall:
        """按 LangGraph Tool Call ID 写入执行结果。"""
        result = await self.session.execute(
            select(ToolCall).where(ToolCall.tool_call_id == tool_call_id)
        )
        tool_call = result.scalar_one()
        tool_call.tool_result = tool_result
        tool_call.status = status
        await self.session.flush()
        return tool_call

    async def get_run_result_message(
        self,
        run_id: str,
    ) -> Message | None:
        """通过输出消息指针读取指定 Run 的结果。"""
        result = await self.session.execute(
            select(Message)
            .join(AgentRun, AgentRun.output_message_id == Message.id)
            .where(
                AgentRun.id == run_id, Message.agent_run_id == AgentRun.id,
                Message.agent_session_id == AgentRun.agent_session_id,
                Message.role.in_(("ai", "assistant")),
                func.coalesce(Message.message_type, "text").not_in(AUDIT_MESSAGE_TYPES),
            )
            .options(selectinload(Message.tool_calls))
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def _create_message(
        self,
        *,
        agent_session_id: int | str,
        role: str,
        content: str,
        agent_run_id: str | None = None,
        request_id: str | None = None,
        image_content: str | None = None,
        message_type: str = "text",
        status: str = "completed",
        sequence: int | None = None,
        started_at: datetime | None = None,
        finished_at: datetime | None = None,
        execution_status: str | None = "completed",
        operation_id: str | None = None,
        usage: dict | None = None,
        commit: bool = False,
        msg_metadata: dict | None = None,
    ) -> Message:
        """创建一条持久化消息：未指定序号时分配会话内稳定序号并记录开始时间。"""
        if sequence is None:
            sequence = await self.next_sequence(agent_session_id)
        now = datetime.now(UTC)
        message = Message(
            agent_session_id=int(agent_session_id),
            agent_run_id=agent_run_id,
            role=role,
            content=content,
            image_content=image_content,
            request_id=request_id,
            message_type=message_type,
            status=status,
            sequence=sequence,
            started_at=started_at or now,
            finished_at=finished_at,
            execution_status=execution_status,
            operation_id=operation_id,
            usage=usage,
            msg_metadata=dict(msg_metadata or {}),
        )
        self.session.add(message)
        await self.session.flush()
        if commit:
            await self.session.commit()
        return message

    async def next_sequence(self, agent_session_id: int | str) -> int:
        """返回指定会话的下一个展示序号。

        审计行使用 ProtocolEvent 的 seq（Run 内顺序），不参与会话级序号分配，
        避免流式事件序号污染普通消息的展示顺序。
        """
        result = await self.session.execute(
            select(func.max(Message.sequence)).where(
                Message.agent_session_id == int(agent_session_id),
                func.coalesce(Message.message_type, "text").not_in(
                    AUDIT_MESSAGE_TYPES
                ),
            )
        )
        return int(result.scalar() or 0) + 1
