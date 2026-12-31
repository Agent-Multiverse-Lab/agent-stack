"""将 Agent 消息投影为会话更新。每次调用只处理一次图执行。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from langchain_core.messages import AIMessage
from langgraph.types import StateSnapshot

from backend.services.agent_service.base_state import AgentStateDTO
from backend.services.agent_service.event_types import COMPRESSION_EVENTS, DELTA_EVENTS
from backend.services.agent_service.event_types import AgentSessionEventType as EventType
from backend.services.agent_service.stream_message import AgentCheckpoint, AgentStreamMessage, GraphEvent, ModelEvent, ToolEvent

if TYPE_CHECKING:
    from backend.services.agent_service.execution.message_audit import MessageAuditCollector


@dataclass
class AgentStreamResult:
    """流中断时保留当前消息的正文，正常结束时提供最终快照。"""

    text_parts: list[str] = field(default_factory=list)
    checkpoint: StateSnapshot | None = None
    rejected_calls: set[tuple[str, str]] = field(default_factory=set)

    def partial_message(self) -> AIMessage | None:
        return AIMessage(content="".join(self.text_parts)) if self.text_parts else None

    def final_checkpoint(self) -> StateSnapshot:
        if self.checkpoint is None:
            raise RuntimeError("Agent 输出流缺少 agent_checkpoint 结束事件或快照")
        return self.checkpoint


async def process_agent_stream(
    stream_events: AsyncIterator[AgentStreamMessage],
    *,
    thread_id: str,
    result: AgentStreamResult,
    audit: MessageAuditCollector | None = None,
    persist_state: Callable[[AgentStateDTO], Awaitable[None]] | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """聊天与恢复共用此入口。异常和取消交回调用方处理。"""
    last_state = None
    message_ids = {}
    current_key = None

    async for event in stream_events:
        payload = event.payload
        if isinstance(payload, AgentCheckpoint):
            result.checkpoint = payload.checkpoint
            return

        source: dict[str, Any] = {"type": event.type, "namespace": list(event.namespace)}
        if event.has_position:
            source.update(seq=event.seq, timestamp=event.timestamp)
        if event.event_id:
            source["event_id"] = event.event_id

        if isinstance(payload, GraphEvent):
            if event.type == EventType.STATE_UPDATED:
                if event.namespace:
                    continue
                if audit is not None and event.has_position:
                    await audit.record_tool_errors(event, payload.data.get("messages", []), result.rejected_calls)
                state: AgentStateDTO = {"agent_todo": list(payload.data.get("todos") or [])}
                if state != last_state:
                    if persist_state is not None:
                        await persist_state(state)
                    last_state = state
                    yield {**source, "agent_state": state}
            elif event.type == EventType.TASK_UPDATED:
                yield {**source, "task": payload.data}
            elif event.type in COMPRESSION_EVENTS:
                yield source
            continue

        if isinstance(payload, ModelEvent) and payload.metadata.get("thread_id", thread_id) != thread_id:
            continue
        if audit is not None and event.has_position and not await audit.consume(event):
            continue

        if isinstance(payload, ToolEvent):
            source["tool_call_id"] = payload.tool_call_id
            if event.type == EventType.TOOL_STARTED:
                yield {**source, "tool_name": payload.tool_name, "input": payload.input}
            elif event.type == EventType.TOOL_OUTPUT_DELTA:
                yield {**source, "delta": payload.delta}
            elif event.type in {EventType.TOOL_FINISHED, EventType.TOOL_RESULT}:
                yield {**source, "output": payload.output}
            elif event.type == EventType.TOOL_ERROR:
                yield {**source, "message": payload.message}
            continue

        key = (event.namespace, payload.source_id)
        if event.type == EventType.MODEL_STARTED:
            current_key = key
            message_ids[key] = payload.operation_id or str(uuid.uuid4())
            result.text_parts.clear()
            continue
        if event.type == EventType.MODEL_COMPLETED:
            message_ids.pop(key, None)
            continue
        if event.type not in DELTA_EVENTS and event.type != EventType.TOOL_CALL_ADDED:
            continue
        if key not in message_ids:
            message_ids[key] = str(uuid.uuid4())
        source.update(message_id=message_ids[key], index=payload.index)
        if event.type == EventType.TOOL_CALL_ADDED:
            # 只发送完整工具参数，调用 ID 与后续执行事件一致。
            block = payload.block
            if block:
                yield {
                    **source,
                    "tool_call_id": block["id"],
                    "name": block.get("name"),
                    "args": block.get("args", {}),
                }
            continue
        if event.type == EventType.OUTPUT_TEXT_DELTA and (current_key is None or current_key == key):
            result.text_parts.append(payload.delta)
        yield {**source, "delta": payload.delta}
