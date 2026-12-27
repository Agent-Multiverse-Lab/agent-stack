"""按一次 Agent 执行的消息顺序审计模型和工具。仅在生命周期边界提交短事务。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import monotonic
from typing import Any, TypedDict

from backend.infrastructure.database import postgres_manager
from backend.services.agent_service.event_types import AgentSessionEventType as EventType
from backend.services.agent_service.repositories.model_message_audit_repository import ModelMessageAuditRepository
from backend.services.agent_service.repositories.tool_message_audit_repository import ToolMessageAuditRepository
from backend.services.agent_service.stream_message import AgentStreamMessage, ModelEvent, ToolEvent, json_safe


@dataclass(slots=True)
class _ModelOperation:
    """保存单次 Model 生命周期的进程内聚合状态。"""

    operation_id: str
    monotonic_started_at: float | None
    content_parts: list[str] = field(default_factory=list)
    reasoning_parts: list[str] = field(default_factory=list)
    content_blocks: list[dict[str, Any]] = field(default_factory=list)


class _AuditOwner(TypedDict):
    uid: str
    run_id: str
    request_id: str
    thread_id: str
    worker_id: str


class _ToolTerminal(_AuditOwner):
    tool_call_id: str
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
        self._owner: _AuditOwner = {
            "uid": uid,
            "run_id": run_id,
            "request_id": request_id,
            "thread_id": thread_id,
            "worker_id": worker_id,
        }
        self._models: dict[tuple[tuple[str, ...], str], _ModelOperation] = {}
        self._tools: dict[str, float | None] = {}
        self.last_model_operation_id: str | None = None

    async def consume(self, event: AgentStreamMessage) -> None:
        payload = event.payload
        if isinstance(payload, ModelEvent):
            await self._consume_model(event, payload)
        elif isinstance(payload, ToolEvent):
            await self._consume_tool(event, payload)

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
        async with postgres_manager.get_async_session_context() as db:
            await ModelMessageAuditRepository(db).finish(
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
                    "tool_calls": [block for block in blocks if block.get("type") == "tool_call"],
                    "finished_sequence": seq,
                    "finish_metadata": json_safe(model.attributes),
                },
            )
        del self._models[key]

    async def _consume_tool(self, event: AgentStreamMessage, tool: ToolEvent) -> None:
        if event.type == EventType.TOOL_OUTPUT_DELTA:
            return
        tool_call_id = tool.tool_call_id
        if not tool_call_id:
            raise ValueError("Tool lifecycle 缺少稳定 tool_call_id")
        seq, time = _position(event)
        if event.type == EventType.TOOL_STARTED:
            tool_input = tool.input
            if tool_input is None:
                tool_input = {}
            if not isinstance(tool_input, dict):
                raise ValueError("tool-started input 必须是对象")
            start = monotonic()
            async with postgres_manager.get_async_session_context() as db:
                _, created = await ToolMessageAuditRepository(db).start(
                    **self._owner,
                    tool_call_id=tool_call_id,
                    tool_name=tool.tool_name,
                    tool_input=dict(tool_input),
                    sequence=seq,
                    started_at=time,
                    metadata={"namespace": list(event.namespace)},
                )
            self._tools.setdefault(tool_call_id, start if created else None)
            return

        output = tool.output
        content = _tool_output_content(output)
        failed = isinstance(output, dict) and output.get("status") == "error"
        error_message = (content or "Tool 执行失败") if failed else None
        if event.type == EventType.TOOL_RESULT:
            async with postgres_manager.get_async_session_context() as db:
                await ToolMessageAuditRepository(db).record_unstarted_result(
                    **self._owner,
                    tool_call_id=tool_call_id,
                    output=output,
                    content=content,
                    error_message=error_message,
                    finished_at=time,
                    sequence=seq,
                    namespace=list(event.namespace),
                )
            return

        terminal: _ToolTerminal = {
            **self._owner,
            "tool_call_id": tool_call_id,
            "finished_at": time,
            "duration_ms": _duration_ms(self._tools.get(tool_call_id)),
            "finished_sequence": seq,
        }
        async with postgres_manager.get_async_session_context() as db:
            repository = ToolMessageAuditRepository(db)
            if event.type == EventType.TOOL_ERROR:
                # 图中断也会触发 tool-error，等待 Run 结算决定最终状态。
                await repository.observe_error(**terminal, error_message=tool.message or "Tool 执行失败")
            elif error_message is None:
                await repository.complete(**terminal, output=output, content=content)
            else:
                await repository.fail(**terminal, output=output, content=content, error_message=error_message)
        self._tools.pop(tool_call_id, None)


def _tool_output_content(output: Any) -> str:
    """将 ToolMessage output 规整为兼容展示文本，同时保留原始 output metadata。"""
    value = output.get("content") if isinstance(output, dict) else output
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)
