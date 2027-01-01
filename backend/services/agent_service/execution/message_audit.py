"""按一次 Agent 执行的消息顺序审计模型和工具。仅在生命周期边界提交短事务。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import monotonic
from typing import Any, TypedDict, cast

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from backend.infrastructure.database import postgres_manager
from backend.infrastructure.observability import log_identifier, logger
from backend.services.agent_service.event_types import AgentSessionEventType as EventType
from backend.services.agent_service.repositories.agent_message_repository import AgentMessageRepository
from backend.services.agent_service.repositories.model_message_audit_repository import ModelMessageAuditRepository
from backend.services.agent_service.repositories.tool_message_audit_repository import ToolMessageAuditRepository
from backend.services.agent_service.stream_message import AgentStreamMessage, ModelEvent, ToolEvent, json_safe
from backend.services.agent_service.tool_results import tool_declarations, tool_output_content


@dataclass(slots=True)
class _ModelOperation:
    """保存单次 Model 生命周期的进程内聚合状态。"""

    operation_id: str
    monotonic_started_at: float | None
    content_parts: list[str] = field(default_factory=list)
    reasoning_parts: list[str] = field(default_factory=list)
    content_blocks: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class _ToolOperation:
    name: str
    source_model_message_id: int
    monotonic_started_at: float | None


@dataclass(frozen=True, slots=True)
class _Declaration:
    message_id: int
    sequence: int


class AuditOwner(TypedDict):
    uid: str
    run_id: str
    request_id: str
    thread_id: str
    worker_id: str


class _ToolTerminal(AuditOwner):
    tool_call_id: str
    source_model_message_id: int | None
    finished_at: datetime
    duration_ms: int | None
    finished_sequence: int


def _position(event: AgentStreamMessage) -> tuple[int, datetime]:
    seq, timestamp = event.seq, event.timestamp
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
        raise ValueError("消息审计缺少有效 seq")
    if not isinstance(timestamp, int | float) or isinstance(timestamp, bool):
        raise ValueError("消息审计缺少有效 timestamp")
    return seq, datetime.fromtimestamp(timestamp / 1000, UTC)


def _duration_ms(start: float | None) -> int | None:
    return max(0, round((monotonic() - start) * 1000)) if start is not None else None


def _last_tool_batch(messages: list[BaseMessage]) -> tuple[AIMessage | None, list[ToolMessage]]:
    """只看最近的模型声明和紧随其后的工具结果，遇到新输入就停止。"""
    outputs = []
    for message in reversed(messages):
        if isinstance(message, AIMessage):
            return message, outputs[::-1]
        if not isinstance(message, ToolMessage):
            break
        outputs.append(message)
    return None, []


async def persist_tool_error(
    tools: ToolMessageAuditRepository, *, owner: AuditOwner, message: ToolMessage,
    source_model_message_id: int, rejected: bool, position: tuple[int, datetime] | None = None,
) -> None:
    """状态事件和兜底检查点共用同一条写入路径。只保存图实际返回的错误。"""
    output = json_safe(message)
    reason = tool_output_content(output) or "工具执行失败"
    sequence, finished_at = position if position else (None, datetime.now(UTC))
    if rejected:
        await tools.record_unstarted_result(
            **owner, tool_call_id=message.tool_call_id, output=output, error_message=reason,
            source_model_message_id=source_model_message_id, source="approval_rejection",
            finished_at=finished_at, sequence=sequence, namespace=[],
        )
    else:
        await tools.fail(
            **owner, tool_call_id=message.tool_call_id, output=output, error_message=reason,
            source_model_message_id=source_model_message_id, finished_at=finished_at,
            duration_ms=None, finished_sequence=None,
        )


class MessageAuditCollector:
    """同一 Run 共用归属和时钟，按模型来源或工具调用分别聚合。"""

    def __init__(
        self,
        *,
        uid: str,
        run_id: str,
        request_id: str,
        thread_id: str,
        worker_id: str,
    ):
        self._owner: AuditOwner = {
            "uid": uid,
            "run_id": run_id,
            "request_id": request_id,
            "thread_id": thread_id,
            "worker_id": worker_id,
        }
        self._models: dict[tuple[tuple[str, ...], str], _ModelOperation] = {}
        self._declarations: dict[tuple[tuple[str, ...], str], _Declaration] = {}
        self._pending_errors: dict[tuple[str, str], int] = {}
        self._tools: dict[tuple[tuple[str, ...], str], _ToolOperation] = {}
        self.last_model_operation_id: str | None = None

    async def bind_resume(self, messages: list[BaseMessage]) -> None:
        """恢复时没有原模型事件。只为当前等待点尚未返回的工具绑定声明。"""
        source, outputs = _last_tool_batch(messages)
        if source is None or not source.id:
            return
        pending = {call_id for call in source.tool_calls if (call_id := call.get("id"))}
        pending.difference_update(message.tool_call_id for message in outputs)
        if not pending:
            return
        async with postgres_manager.get_async_session_context() as db:
            message = await AgentMessageRepository(db).get_message_by_langgraph_id(
                thread_id=self._owner["thread_id"], user_id=self._owner["uid"], langgraph_message_id=source.id,
            )
            if message is None:
                raise ValueError("等待点缺少已保存的模型声明")
            for call_id in pending:
                self._declarations[(), call_id] = _Declaration(cast(int, message.id), -1)

    async def record_tool_errors(
        self, event: AgentStreamMessage, messages: list[BaseMessage], rejected_calls: set[tuple[str, str]],
    ) -> None:
        """在下一次模型输出之前保存已确认的拒绝和原生工具错误。"""
        if not (rejected_calls or self._pending_errors):
            return
        source, outputs = _last_tool_batch(messages)
        if source is None or not source.id:
            return
        for message in outputs:
            key = source.id, message.tool_call_id
            rejected = key in rejected_calls
            if message.status != "error" or (not rejected and key not in self._pending_errors):
                continue
            source_id = self._declarations[(), message.tool_call_id].message_id if rejected else self._pending_errors[key]
            async with postgres_manager.get_async_session_context() as db:
                await persist_tool_error(
                    ToolMessageAuditRepository(db), owner=self._owner, message=message,
                    source_model_message_id=source_id, rejected=rejected, position=_position(event),
                )
            rejected_calls.discard(key)
            self._pending_errors.pop(key, None)

    async def consume(self, event: AgentStreamMessage) -> bool:
        """已被后续同号声明取代的旧工具事件不再写库或转发。"""
        payload = event.payload
        if isinstance(payload, ModelEvent):
            await self._consume_model(event, payload)
        elif isinstance(payload, ToolEvent):
            declaration = self._declarations.get((event.namespace, payload.tool_call_id))
            if declaration and event.seq is not None and event.seq <= declaration.sequence:
                return False
            await self._consume_tool(event, payload, declaration)
        return True

    async def _consume_model(self, event: AgentStreamMessage, model: ModelEvent) -> None:
        key = (event.namespace, model.source_id)
        operation = self._models.get(key)
        if event.type == EventType.MODEL_STARTED:
            operation_id = model.operation_id
            if not operation_id:
                raise ValueError("message-start 缺少稳定 Model operation id")
            if operation is not None and operation.operation_id != operation_id:
                raise ValueError("同一 Model lifecycle 不能更换 operation id")
            seq, started_at = _position(event)
            start = monotonic()
            async with postgres_manager.get_async_session_context() as db:
                _, created = await ModelMessageAuditRepository(db).start(
                    **self._owner,
                    operation_id=operation_id,
                    sequence=seq,
                    started_at=started_at,
                    metadata={
                        "id": model.message_id or operation_id,
                        "audit_kind": "model",
                        "namespace": list(event.namespace),
                        "model_run_id": model.metadata.get("run_id"),
                        "start_metadata": json_safe(model.attributes),
                    },
                )
            if operation is None:
                self._models[key] = _ModelOperation(operation_id, start if created else None)
            self.last_model_operation_id = operation_id
            return

        if operation is None:
            return
        if event.type == EventType.OUTPUT_TEXT_DELTA:
            operation.content_parts.append(model.delta)
        if event.type == EventType.REASONING_DELTA:
            operation.reasoning_parts.append(model.delta)
        if model.block is not None:
            operation.content_blocks.append(dict(model.block))
        if event.type != EventType.MODEL_COMPLETED:
            return

        seq, finished_at = _position(event)
        duration_ms = _duration_ms(operation.monotonic_started_at)
        blocks = json_safe(operation.content_blocks)
        calls = tool_declarations([block for block in blocks if block.get("type") == "tool_call"])
        async with postgres_manager.get_async_session_context() as db:
            message = await ModelMessageAuditRepository(db).finish(
                **self._owner,
                operation_id=operation.operation_id,
                content="".join(operation.content_parts),
                finished_at=finished_at,
                duration_ms=duration_ms,
                usage=model.usage,
                metadata={
                    "namespace": list(event.namespace),
                    "content": blocks,
                    "reasoning_content": "".join(operation.reasoning_parts),
                    "tool_calls": calls,
                    "finished_sequence": seq,
                    "finish_metadata": json_safe(model.attributes),
                },
            )
            for call in calls:
                if not call.get("id"):
                    continue
                tool_key = event.namespace, call["id"]
                if tool_key in self._tools:
                    raise ValueError("同一命名空间不能并发执行同号工具")
                self._declarations[tool_key] = _Declaration(cast(int, message.id), seq)
        del self._models[key]

    async def _consume_tool(
        self, event: AgentStreamMessage, tool: ToolEvent, declaration: _Declaration | None,
    ) -> None:
        if event.type == EventType.TOOL_OUTPUT_DELTA:
            return
        tool_call_id = tool.tool_call_id
        if not tool_call_id:
            raise ValueError("Tool lifecycle 缺少稳定 tool_call_id")
        seq, time = _position(event)
        key = event.namespace, tool_call_id
        source_id = declaration.message_id if declaration else None
        if event.type == EventType.TOOL_STARTED:
            tool_input = tool.input
            if tool_input is None:
                tool_input = {}
            if not isinstance(tool_input, dict):
                raise ValueError("tool-started input 必须是对象")
            start = monotonic()
            self._log_tool(tool, tool.tool_name, "started")
            async with postgres_manager.get_async_session_context() as db:
                message, created = await ToolMessageAuditRepository(db).start(
                    source_model_message_id=source_id,
                    **self._owner,
                    tool_call_id=tool_call_id,
                    tool_name=tool.tool_name,
                    tool_input=dict(tool_input),
                    sequence=seq,
                    started_at=time,
                    metadata={"namespace": list(event.namespace)},
                )
                self._tools.setdefault(key, _ToolOperation(
                    tool.tool_name, cast(int, message.msg_metadata["source_model_message_id"]), start if created else None,
                ))
            return

        output = tool.output
        failed = isinstance(output, dict) and output.get("status") == "error"
        error_message = (tool_output_content(output) or "Tool 执行失败") if failed else None
        # 在写库前记录观察到的事件。数据库不可写时也能定位最后一条工具调用。
        active = self._tools.get(key)
        name = active.name if active else tool.tool_name
        if not name and isinstance(output, dict):
            name = output.get("name")
        duration_ms = _duration_ms(active.monotonic_started_at if active else None)
        if event.type == EventType.TOOL_ERROR:
            # 图等待也会产生 tool-error，不能在这里断言最终失败。
            self._log_tool(tool, name, "awaiting_terminal", duration_ms)
        else:
            self._log_tool(tool, name, "failed" if failed else "completed", duration_ms)
        if event.type == EventType.TOOL_RESULT:
            async with postgres_manager.get_async_session_context() as db:
                await ToolMessageAuditRepository(db).record_unstarted_result(
                    **self._owner,
                    tool_call_id=tool_call_id,
                    output=output,
                    error_message=error_message,
                    finished_at=time,
                    sequence=seq,
                    namespace=list(event.namespace),
                    source_model_message_id=source_id,
                )
            return

        terminal: _ToolTerminal = {
            **self._owner,
            "tool_call_id": tool_call_id,
            "source_model_message_id": active.source_model_message_id if active else source_id,
            "finished_at": time,
            "duration_ms": duration_ms,
            "finished_sequence": seq,
        }
        async with postgres_manager.get_async_session_context() as db:
            repository = ToolMessageAuditRepository(db)
            if event.type == EventType.TOOL_ERROR:
                # 图中断也会触发 tool-error，等待 Run 结算决定最终状态。
                row = await repository.observe_error(**terminal, error_message=tool.message or "Tool 执行失败")
                metadata = cast(dict[str, Any], row.msg_metadata)
                model_id = metadata.get("source_model_operation_id")
                if not event.namespace and model_id and metadata.get("awaiting_run_terminal"):
                    self._pending_errors[model_id, tool_call_id] = metadata["source_model_message_id"]
            elif error_message is None:
                await repository.complete(**terminal, output=output)
            else:
                await repository.fail(**terminal, output=output, error_message=error_message)
        self._tools.pop(key, None)

    def _log_tool(self, tool: ToolEvent, name: str, status: str, duration_ms: int | None = None) -> None:
        log = logger.info
        reason = "-"
        if status == "failed":
            log, reason = logger.error, "tool_error"
        elif status == "awaiting_terminal":
            # 仅记录中间件发送的异常类型，原生工具事件可能携带异常正文。
            reason = tool.message if re.fullmatch(r"[A-Za-z]{1,60}(?:Error|Interrupt|Exception)", tool.message) else "tool_error"
            if reason != "GraphInterrupt":
                log = logger.warning
        log(
            "agent.tool run_id=%s thread_id=%s tool_call_id=%s tool=%s event=%s status=%s duration_ms=%s reason=%s",
            log_identifier(self._owner["run_id"]), log_identifier(self._owner["thread_id"]),
            log_identifier(tool.tool_call_id), log_identifier(name), tool.type.value.rsplit(".", 1)[-1],
            status, duration_ms if duration_ms is not None else "-", reason,
        )
