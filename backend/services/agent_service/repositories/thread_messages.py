"""主会话历史查询，搜索、定位与工具详情共用消息可见范围。"""

from datetime import UTC, datetime

from sqlalchemy import JSON, BigInteger, String, and_, case, cast, column, func, literal, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from backend.infrastructure.database.models import TOOL_AUDIT_MESSAGE_TYPE, AgentRun, AgentRunExecution, AgentSession, Message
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

    def _declarations(self):
        """缺少声明或空数组才可读取正文，异常格式既不展示也不展开。"""
        calls = Message.msg_metadata["tool_calls"]
        if self.db.get_bind().dialect.name == "sqlite":
            kind = func.json_type(Message.msg_metadata, "$.tool_calls")
        else:
            kind = func.json_typeof(calls)
        array = case((kind == "array", calls), else_=literal([], type_=JSON))
        plain = or_(kind.is_(None), and_(kind == "array", func.json_array_length(array) == 0))
        return plain, array

    def _messages(self, *, tools_in_thread: str | None = None):
        # 与会话页一致，按实际消费输入的执行段顺序排列。
        history_time = func.coalesce(AgentRun.created_at, Message.created_at).label("history_time")
        plain, _ = self._declarations()
        visible = and_(plain, Message.content != "")
        content = Message.content
        if tools_in_thread is not None:
            # 可定位的工具消息与摘要使用完全相同的范围，保留空正文防止泄露参数。
            sources = self._tool_rows(tools_in_thread).with_only_columns(Message.id)
            visible = or_(visible, Message.id.in_(sources))
            content = case((plain, Message.content), else_="").label("content")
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

        statement = self._messages(tools_in_thread=thread_id if include_tools else None).where(AgentSession.thread_id == thread_id)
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

    def _tool_sources(self, thread_id: str):
        """恢复只能沿同一用户、会话和轮次明确中断的父执行查找声明。"""
        runs = (
            select(
                AgentRun.id, AgentRun.agent_session_id, AgentRun.turn_id, AgentRun.agent_status,
                case((AgentRun.run_type == "resume", AgentRun.created_by_run_id)).label("parent_id"),
            )
            .join(AgentSession, AgentSession.id == AgentRun.agent_session_id)
            .where(
                self.visible, AgentSession.thread_id == thread_id, AgentRun.thread_id == thread_id,
                AgentRun.uid == AgentSession.uid, AgentRun.agent_id == AgentSession.agent_id,
            )
            .cte()
        )
        sources = select(
            runs.c.id.label("execution_id"), runs.c.id.label("source_id"),
            runs.c.agent_session_id, runs.c.turn_id, runs.c.parent_id,
        ).cte(recursive=True)
        # UNION 对重复的父子关系去重，即使历史数据中存在环也能终止。
        return sources.union(
            select(sources.c.execution_id, runs.c.id, runs.c.agent_session_id, runs.c.turn_id, runs.c.parent_id)
            .select_from(sources)
            .join(runs, runs.c.id == sources.c.parent_id)
            .where(
                runs.c.agent_session_id == sources.c.agent_session_id, runs.c.agent_status == "interrupted",
                runs.c.turn_id == sources.c.turn_id, runs.c.turn_id != "",
            )
        )

    def _tool_rows(self, thread_id: str):
        """按声明消息、会话和轮次核对工具执行，只投影白名单名称和固定状态。"""
        tool = aliased(Message)
        sources = self._tool_sources(thread_id)
        name = tool.msg_metadata["tool_name"].as_string()
        status = case(
            (tool.execution_status == "completed", "success"),
            (tool.execution_status == "failed", "error"),
            (tool.execution_status.in_(_SUMMARY_STATUSES), tool.execution_status),
            else_="unknown",
        )

        _, array = self._declarations()
        source = tool.msg_metadata["source_model_message_id"]
        if self.db.get_bind().dialect.name == "sqlite":
            source_id = case((func.json_type(tool.msg_metadata, "$.source_model_message_id") == "integer", source.as_integer()))
            calls = func.json_each(array).table_valued(column("value", JSON), "type")
            declaration = case((calls.c.type == "object", calls.c.value))
            string_id = func.json_type(declaration, "$.id") == "text"
        else:
            # 先验证 JSON 数字再转换，防止错误类型或超长数字中断整个历史查询。
            raw_id = cast(source, String)
            source_id = case((raw_id.regexp_match(r"^[1-9][0-9]{0,9}$"), cast(raw_id, BigInteger)))
            calls = func.json_array_elements(array).table_valued(column("value", JSON))
            declaration = calls.c.value
            string_id = func.json_typeof(declaration["id"]) == "string"
        declared_name = declaration["name"].as_string()
        declared_id = declaration["id"].as_string()
        declared = select(1).select_from(calls).correlate(Message, tool)
        # 即使某个非白名单调用尚未执行，混合声明整行也不允许定位。
        blocked = declared.where(or_(declared_name.is_(None), declared_name.not_in(_SUMMARY_TOOLS))).exists()
        matched = declared.where(string_id, declared_id == tool.operation_id, declared_name == name).exists()

        return (
            select(Message.id.label("source_id"), tool.id.label("audit_id"), name.label("name"), status.label("status"))
            .select_from(sources)
            .join(tool, and_(
                tool.agent_session_id == sources.c.agent_session_id, tool.agent_run_id == sources.c.execution_id,
            ))
            .join(Message, and_(
                Message.id == source_id, Message.agent_session_id == sources.c.agent_session_id,
                Message.agent_run_id == sources.c.source_id,
            ))
            .where(
                Message.role.in_(("assistant", "ai")),
                tool.role == "tool", tool.message_type == TOOL_AUDIT_MESSAGE_TYPE, tool.status == "completed",
                tool.execution_status != "running", tool.operation_id != "", name.in_(_SUMMARY_TOOLS), matched, ~blocked,
            )
        )

    async def tools(self, thread_id: str, message_ids: list[int], limit: int):
        statement = self._tool_rows(thread_id).where(Message.id.in_(message_ids))
        return (await self.db.execute(statement.order_by(statement.selected_columns.audit_id).limit(limit))).all()
