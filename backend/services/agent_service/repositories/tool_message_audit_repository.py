"""在当前 Run 的租约下，将一次工具执行绑定到发起它的模型消息。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from sqlalchemy import String, and_, cast, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import MODEL_AUDIT_MESSAGE_TYPE, TOOL_AUDIT_MESSAGE_TYPE, AgentRun, Message
from backend.services.agent_service.repositories.agent_run_repository import AgentRunRepository
from backend.services.agent_service.repositories.agent_turn_repository import get_turn_wait


class ToolMessageAuditRepository:
    """以当前 Run lease 为边界持久化 ToolMessage 生命周期。"""

    def __init__(self, db_session: AsyncSession):
        self.db = db_session
        self.run_repo = AgentRunRepository(db_session)

    async def start(
        self,
        *,
        uid: str,
        run_id: str,
        request_id: str,
        thread_id: str,
        worker_id: str,
        tool_call_id: str,
        tool_name: str,
        tool_input: dict[str, Any],
        sequence: int,
        started_at: datetime,
        metadata: dict[str, Any] | None = None,
        source_model_message_id: int | None = None,
    ) -> tuple[Message, bool]:
        """幂等创建 running 的 Tool 审计消息。"""
        operation_id = tool_call_id.strip()
        normalized_name = tool_name.strip()
        if not operation_id:
            raise ValueError("Tool tool_call_id 不能为空")
        if not normalized_name:
            raise ValueError("Tool tool_name 不能为空")
        if sequence < 0:
            raise ValueError("Tool sequence 不能为负数")

        run = await self._lock_run(
            uid=uid,
            run_id=run_id,
            request_id=request_id,
            thread_id=thread_id,
            worker_id=worker_id,
        )
        declaration = await self._declaration(run, operation_id, source_model_message_id)
        existing = await self._get(run_id, operation_id, declaration["source_model_message_id"])
        if existing is not None:
            self._require_same_owner(
                existing,
                agent_session_id=int(run.agent_session_id),
                request_id=request_id,
            )
            # LangGraph 恢复检查点后从头编号，只有该检查点的等待调用可以跨执行重放。
            wait = get_turn_wait(run)
            resuming_wait = (
                normalized_name == "wait_for_turns"
                and existing.execution_status == "running"
                and wait is not None
                and any(group.get("tool_call_id") == operation_id for group in wait["groups"])
            )
            self._require_same_start(
                existing,
                tool_name=normalized_name,
                tool_input=tool_input,
                sequence=sequence,
                resuming_wait=resuming_wait,
            )
            if resuming_wait and existing.msg_metadata.get("awaiting_run_terminal"):
                # 挂起时收到的 tool-error 是临时记录，终态和结束时间以真正返回的结果为准。
                existing.msg_metadata = {
                    key: value for key, value in existing.msg_metadata.items()
                    if key not in {"error_message", "finished_sequence", "awaiting_run_terminal"}
                }
                existing.finished_at = None
                existing.duration_ms = None
                await self.db.flush()
            return existing, False

        if declaration["tool_name"] != normalized_name:
            raise ValueError("工具名称与模型声明不一致")
        message = Message(
            agent_session_id=int(run.agent_session_id),
            agent_run_id=run.id,
            role="tool",
            content="",
            message_type=TOOL_AUDIT_MESSAGE_TYPE,
            msg_metadata={
                **dict(metadata or {}),
                "audit_kind": "tool",
                "tool_call_id": operation_id,
                **declaration,
                "input": dict(tool_input),
            },
            request_id=request_id,
            status="completed",
            operation_id=operation_id,
            started_at=started_at,
            sequence=sequence,
            execution_status="running",
        )
        self.db.add(message)
        await self.db.flush()
        await self.db.refresh(message)
        return message, True

    async def complete(
        self,
        *,
        uid: str,
        run_id: str,
        request_id: str,
        thread_id: str,
        worker_id: str,
        tool_call_id: str,
        output: Any,
        finished_at: datetime,
        duration_ms: int | None,
        finished_sequence: int | None,
        source_model_message_id: int | None = None,
    ) -> Message:
        """完成同一 Tool 审计消息（成功）。"""
        return await self._finish(
            uid=uid,
            run_id=run_id,
            request_id=request_id,
            thread_id=thread_id,
            worker_id=worker_id,
            tool_call_id=tool_call_id,
            execution_status="completed",
            output=output,
            error_message=None,
            finished_at=finished_at,
            duration_ms=duration_ms,
            finished_sequence=finished_sequence,
            source_model_message_id=source_model_message_id,
        )

    async def fail(
        self,
        *,
        uid: str,
        run_id: str,
        request_id: str,
        thread_id: str,
        worker_id: str,
        tool_call_id: str,
        error_message: str,
        output: Any,
        finished_at: datetime,
        duration_ms: int | None,
        finished_sequence: int | None,
        source_model_message_id: int | None = None,
    ) -> Message:
        """关闭失败 Tool 审计消息。"""
        return await self._finish(
            uid=uid,
            run_id=run_id,
            request_id=request_id,
            thread_id=thread_id,
            worker_id=worker_id,
            tool_call_id=tool_call_id,
            execution_status="failed",
            output=output,
            error_message=error_message,
            finished_at=finished_at,
            duration_ms=duration_ms,
            finished_sequence=finished_sequence,
            source_model_message_id=source_model_message_id,
        )

    async def record_unstarted_result(
        self,
        *,
        uid: str,
        run_id: str,
        request_id: str,
        thread_id: str,
        worker_id: str,
        tool_call_id: str,
        output: Any,
        error_message: str | None,
        finished_at: datetime,
        sequence: int | None,
        namespace: list[str],
        source_model_message_id: int | None = None,
        source: Literal["middleware", "approval_rejection"] = "middleware",
    ) -> Message:
        """中间件直接返回或审批拒绝都没有执行开始时间，审批必须绑定已确认的原始声明。"""
        return await self._finish(
            uid=uid, run_id=run_id, request_id=request_id, thread_id=thread_id, worker_id=worker_id,
            tool_call_id=tool_call_id, execution_status="failed" if error_message is not None else "completed",
            output=output, error_message=error_message, finished_at=finished_at,
            duration_ms=None, finished_sequence=sequence, unstarted_namespace=namespace, unstarted_source=source,
            source_model_message_id=source_model_message_id,
        )

    async def observe_error(
        self,
        *,
        uid: str,
        run_id: str,
        request_id: str,
        thread_id: str,
        worker_id: str,
        tool_call_id: str,
        error_message: str,
        finished_at: datetime,
        duration_ms: int | None,
        finished_sequence: int,
        source_model_message_id: int | None = None,
    ) -> Message:
        """保存裸 tool-error，最终状态由 Run 终态收敛裁决。"""
        operation_id = tool_call_id.strip()
        if not operation_id:
            raise ValueError("Tool tool_call_id 不能为空")
        if duration_ms is not None and duration_ms < 0:
            raise ValueError("Tool duration_ms 不能为负数")
        if finished_sequence < 0:
            raise ValueError("Tool finished_sequence 不能为负数")

        run = await self._lock_run(
            uid=uid,
            run_id=run_id,
            request_id=request_id,
            thread_id=thread_id,
            worker_id=worker_id,
        )
        message = await self._get(run_id, operation_id, source_model_message_id)
        if message is None:
            raise ValueError("Tool error 缺少对应的 start 事实")
        self._require_same_owner(
            message,
            agent_session_id=int(run.agent_session_id),
            request_id=request_id,
        )
        metadata = dict(message.msg_metadata or {})
        if message.execution_status != "running":
            if metadata.get("error_message") != error_message:
                raise ValueError("已关闭 Tool 审计事实不能被不同错误覆盖")
            return message

        metadata["error_message"] = error_message
        metadata["finished_sequence"] = finished_sequence
        metadata["awaiting_run_terminal"] = True
        message.msg_metadata = metadata
        message.finished_at = finished_at
        message.duration_ms = duration_ms
        await self.db.flush()
        await self.db.refresh(message)
        return message

    async def get(
        self, *, run_id: str, operation_id: str, source_model_message_id: int | None = None,
    ) -> Message | None:
        """同一 Run 多次使用同一编号时，必须指定发起调用的模型消息。"""
        return await self._get(run_id, operation_id, source_model_message_id)

    async def pending_error_sources(self, run_id: str) -> set[tuple[int, str]]:
        """只取等待终态的错误与声明编号，避免重新加载已完成工具的完整输出。"""
        rows = await self.db.execute(
            select(Message.operation_id, Message.msg_metadata["source_model_message_id"])
            .where(
                Message.agent_run_id == run_id, Message.role == "tool", Message.message_type == TOOL_AUDIT_MESSAGE_TYPE,
                Message.execution_status == "running", Message.msg_metadata["awaiting_run_terminal"].as_boolean().is_(True),
            )
        )
        return {(source_id, operation_id) for operation_id, source_id in rows if type(source_id) is int}

    async def list_for_run(self, run_id: str) -> list[Message]:
        """按 ProtocolEvent sequence 返回 Run 的 Tool 时间线。"""
        result = await self.db.execute(
            select(Message)
            .where(
                Message.agent_run_id == run_id,
                Message.message_type == TOOL_AUDIT_MESSAGE_TYPE,
                Message.role == "tool",
            )
            .order_by(Message.sequence.asc(), Message.id.asc())
        )
        return list(result.scalars().all())

    async def _finish(
        self,
        *,
        uid: str,
        run_id: str,
        request_id: str,
        thread_id: str,
        worker_id: str,
        tool_call_id: str,
        execution_status: Literal["completed", "failed"],
        output: Any,
        error_message: str | None,
        finished_at: datetime,
        duration_ms: int | None,
        finished_sequence: int | None,
        unstarted_namespace: list[str] | None = None,
        unstarted_source: Literal["middleware", "approval_rejection"] | None = None,
        source_model_message_id: int | None = None,
    ) -> Message:
        """原子关闭 Tool 审计事实。"""
        operation_id = tool_call_id.strip()
        if not operation_id:
            raise ValueError("Tool tool_call_id 不能为空")
        if duration_ms is not None and duration_ms < 0:
            raise ValueError("Tool duration_ms 不能为负数")
        if finished_sequence is not None and finished_sequence < 0:
            raise ValueError("Tool finished_sequence 不能为负数")
        if isinstance(output, dict) and output.get("tool_call_id", operation_id) != operation_id:
            raise ValueError("工具结果与当前 tool_call_id 不匹配")

        run = await self._lock_run(
            uid=uid,
            run_id=run_id,
            request_id=request_id,
            thread_id=thread_id,
            worker_id=worker_id,
        )
        declaration = None
        if unstarted_source is not None:
            declaration = await self._declaration(
                run, operation_id, source_model_message_id,
                approval_rejection=unstarted_source == "approval_rejection",
            )
            source_model_message_id = declaration["source_model_message_id"]
        message = await self._get(run_id, operation_id, source_model_message_id)
        if message is None:
            if declaration is None:
                raise ValueError("Tool terminal 缺少对应的 start 事实")
            message = Message(
                agent_session_id=int(run.agent_session_id), agent_run_id=run.id, request_id=request_id,
                role="tool", message_type=TOOL_AUDIT_MESSAGE_TYPE, operation_id=operation_id,
                content="", sequence=finished_sequence, execution_status="running",
                msg_metadata={
                    **declaration,
                    "audit_kind": "tool", "tool_call_id": operation_id, "namespace": unstarted_namespace,
                    "unstarted": True, "source": unstarted_source,
                },
            )
            self.db.add(message)
        elif bool(message.msg_metadata.get("unstarted")) != (unstarted_source is not None):
            raise ValueError("工具执行与未执行的结果不能互相覆盖")
        elif unstarted_source is not None and message.msg_metadata.get("source") != unstarted_source:
            raise ValueError("未执行的工具结果来源不一致")
        self._require_same_owner(
            message,
            agent_session_id=int(run.agent_session_id),
            request_id=request_id,
        )

        metadata = dict(message.msg_metadata or {})
        if message.execution_status == execution_status:
            if (
                metadata.get("error_message") != error_message
                or _canonical_tool_output(metadata.get("output"))
                != _canonical_tool_output(output)
            ):
                raise ValueError("已关闭 Tool 审计事实不能被不同结果覆盖")
            return message
        if message.execution_status != "running":
            raise ValueError(
                f"Tool 审计事实不能从 {message.execution_status} 转为 {execution_status}"
            )

        metadata.pop("awaiting_run_terminal", None)
        message.finished_at = message.finished_at or finished_at
        if duration_ms is not None:
            message.duration_ms = duration_ms
        message.execution_status = execution_status
        metadata["output"] = output
        metadata["error_message"] = error_message
        if finished_sequence is not None:
            metadata["finished_sequence"] = finished_sequence
        message.msg_metadata = metadata
        await self.db.flush()
        await self.db.refresh(message)
        return message

    async def _get(
        self, run_id: str, operation_id: str, source_model_message_id: int | None,
    ) -> Message | None:
        statement = select(Message).where(
            Message.agent_run_id == run_id,
            Message.operation_id == operation_id,
            Message.role == "tool",
            Message.message_type == TOOL_AUDIT_MESSAGE_TYPE,
        )
        if source_model_message_id is not None:
            statement = statement.where(
                cast(Message.msg_metadata["source_model_message_id"], String) == str(source_model_message_id),
            )
        result = await self.db.execute(statement.limit(2).execution_options(populate_existing=True))
        rows = result.scalars().all()
        if len(rows) > 1:
            raise ValueError("同号工具执行必须指定来源模型消息")
        return rows[0] if rows else None

    async def _declaration(
        self, run: AgentRun, operation_id: str, source_model_message_id: int | None = None,
        *, approval_rejection: bool = False,
    ) -> dict[str, Any]:
        """按恢复链从近到远匹配声明。审批拒绝只接受等待点指定的消息。"""
        run_ids = await self._source_run_ids(run)
        statement = select(
            Message.id, Message.agent_run_id, Message.operation_id,
            Message.msg_metadata["langgraph_message_id"].as_string(),
            Message.msg_metadata["tool_calls"],
        ).where(
            Message.agent_session_id == run.agent_session_id,
            Message.agent_run_id.in_(run_ids),
            Message.status == "completed",
            Message.execution_status == "completed",
            or_(
                and_(Message.role == "assistant", Message.message_type == MODEL_AUDIT_MESSAGE_TYPE),
                and_(Message.role.in_(("assistant", "ai")), Message.message_type == "text"),
            ),
        )
        if approval_rejection:
            if source_model_message_id is None:
                raise ValueError("审批拒绝缺少来源模型声明")
            statement = statement.where(Message.agent_run_id != run.id)
        if source_model_message_id is not None:
            statement = statement.where(Message.id == source_model_message_id)

        matches = {}
        for message_id, run_id, model_id, graph_id, calls in (await self.db.execute(statement)).all():
            if not isinstance(calls, list):
                continue
            for call in calls:
                if isinstance(call, dict) and call.get("id") == operation_id:
                    matches.setdefault(run_id, []).append((message_id, model_id or graph_id, call))
        for run_id in run_ids:
            if run_id not in matches:
                continue
            if len(matches[run_id]) != 1:
                raise ValueError("工具声明有歧义，无法绑定执行结果")
            message_id, model_id, call = matches[run_id][0]
            if not isinstance(call.get("name"), str) or not call["name"] or not isinstance(call.get("args"), dict):
                raise ValueError("模型工具声明的名称或参数无效")
            return {
                "source_model_message_id": message_id, "source_model_operation_id": model_id,
                "tool_name": call["name"], "input": call["args"],
            }
        raise ValueError("工具执行缺少对应的模型声明")

    async def _source_run_ids(self, run: AgentRun) -> list[str]:
        """created_by_run_id 也用于委派和转向，只有显式恢复可以引用上段声明。"""
        run_ids = [run.id]
        current = run
        while current.run_type == "resume":
            parent_id = current.created_by_run_id
            if not parent_id or parent_id in run_ids:
                raise ValueError("恢复执行缺少来源或存在循环")
            parent = await self.db.get(AgentRun, parent_id)
            if (
                parent is None or parent.agent_status != "interrupted"
                or parent.uid != run.uid or parent.agent_id != run.agent_id
                or parent.agent_session_id != run.agent_session_id or parent.thread_id != run.thread_id
                or not run.turn_id or parent.turn_id != run.turn_id
            ):
                raise ValueError("恢复来源必须属于同一用户、会话和轮次的中断执行")
            run_ids.append(parent.id)
            current = parent
        return run_ids

    async def _lock_run(
        self,
        *,
        uid: str,
        run_id: str,
        request_id: str,
        thread_id: str,
        worker_id: str,
    ) -> AgentRun:
        run = await self.run_repo.lock_output_persistence(
            run_id,
            uid=uid,
            worker_id=worker_id,
            agent_session_thread_id=thread_id,
            request_id=request_id,
        )
        if run is None:
            raise ValueError(f"AgentRun 不存在: {run_id}")
        return run

    @staticmethod
    def _require_same_owner(
        message: Message,
        *,
        agent_session_id: int,
        request_id: str,
    ) -> None:
        if (
            int(message.agent_session_id) != agent_session_id
            or message.request_id != request_id
            or message.role != "tool"
            or message.message_type != TOOL_AUDIT_MESSAGE_TYPE
        ):
            raise ValueError("Tool 审计消息必须属于同一 Run、request 和 agent_session")

    @staticmethod
    def _require_same_start(
        message: Message,
        *,
        tool_name: str,
        tool_input: dict[str, Any],
        sequence: int,
        resuming_wait: bool,
    ) -> None:
        metadata = message.msg_metadata if isinstance(message.msg_metadata, dict) else {}
        if (
            metadata.get("unstarted")
            or metadata.get("tool_name") != tool_name
            or metadata.get("input") != tool_input
            or (message.sequence != sequence and not resuming_wait)
        ):
            raise ValueError("重复 Tool start 与已持久化事实不一致")


def _canonical_tool_output(output: Any) -> Any:
    """忽略 LangGraph 写入 State 时补充的 ToolMessage id/name。"""
    if not isinstance(output, dict):
        return output
    return {key: value for key, value in output.items() if key not in {"id", "name"}}
