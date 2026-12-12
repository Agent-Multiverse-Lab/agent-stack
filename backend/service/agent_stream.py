"""将 LangGraph 原始事件转换为会话更新。每次调用只处理一次图执行。"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import asdict, dataclass, field, is_dataclass
from typing import TYPE_CHECKING, Any

from langchain_core.messages import AIMessage, RemoveMessage, ToolMessage
from langgraph.stream import ProtocolEvent
from langgraph.types import Command, StateSnapshot

from backend.agents.base_agent import AgentStreamEnd
from backend.agents.base_state import AgentStateDTO

if TYPE_CHECKING:
    from backend.service.model_message_audit_service import ModelMessageAuditCollector
    from backend.service.tool_message_audit_service import ToolMessageAuditCollector


@dataclass
class AgentStreamResult:
    """流中断时保留当前消息的正文，正常结束时提供最终快照。"""

    text_parts: list[str] = field(default_factory=list)
    checkpoint: StateSnapshot | None = None

    def partial_message(self) -> AIMessage | None:
        return AIMessage(content="".join(self.text_parts)) if self.text_parts else None

    def final_checkpoint(self) -> StateSnapshot:
        if self.checkpoint is None:
            raise RuntimeError("Agent 输出流缺少 agent_checkpoint 结束事件或快照")
        return self.checkpoint


async def process_agent_stream(
    stream_events: AsyncIterator[ProtocolEvent | AgentStreamEnd],
    *,
    thread_id: str,
    result: AgentStreamResult,
    model_audit: ModelMessageAuditCollector | None = None,
    tool_audit: ToolMessageAuditCollector | None = None,
    persist_state: Callable[[AgentStateDTO], Awaitable[None]] | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """聊天与恢复共用此入口。异常和取消交回调用方处理。"""
    last_state = None
    message_ids = {}
    current_id = None

    async for event in stream_events:
        if isinstance(event, AgentStreamEnd):
            result.checkpoint = event.checkpoint
            return

        method = event["method"]
        if method not in {"messages", "tools", "tasks", "values"}:
            continue

        params = event["params"]
        namespace = params.get("namespace") or []
        if method == "values":
            if namespace:
                continue
            state: AgentStateDTO = {"agent_todo": list(params["data"].get("todos") or [])}
            if state != last_state:
                if persist_state is not None:
                    await persist_state(state)
                last_state = state
                yield {"status": "agent_state", "content": state}
            continue

        source = {"method": method, "namespace": namespace}
        if isinstance(event.get("seq"), int) and isinstance(params.get("timestamp"), int | float):
            source.update(seq=event["seq"], timestamp=params["timestamp"])

        if method in {"tools", "tasks"}:
            data = _json_safe(_normalize_tool_event_data(params["data"]))
            payload = {**source, "data": data}
            if method == "tools" and tool_audit is not None and "seq" in source:
                await tool_audit.consume(payload)
            yield {
                "status": "agent_execute_event",
                "namespace": namespace,
                "event": {
                    **payload,
                    # 保留前端沿用的字段拼写。
                    "stream_methods": method,
                    "stream_namesapce": namespace,
                    "stream_data": data,
                },
            }
            continue

        message, raw_metadata = params["data"]
        metadata = {**(raw_metadata or {}), "namespace": namespace}
        if "seq" in source:
            metadata["stream_event"] = source
            if model_audit is not None:
                await model_audit.consume(message, metadata)

        if isinstance(message, RemoveMessage):
            continue
        key = (tuple(namespace), metadata.get("run_id"))
        if isinstance(message, dict) and message.get("event") == "message-start":
            # 与审计器最近开始的模型调用对齐，避免并行子图的正文混在一起。
            current_id = message_ids[key] = str(message.get("id") or uuid.uuid4())
            result.text_parts.clear()
            continue
        if key not in message_ids:
            message_ids[key] = str(uuid.uuid4())
        message_id = message_ids[key]
        if isinstance(message, dict) and "event" in message:
            item = _parse_v3_message(message, message_id=message_id, thread_id=thread_id)
            items = [item] if item else []
        else:
            items = _parse_v2_message(message, message_id=message_id, thread_id=thread_id)

        for item in items:
            content = item.get("content_delta") or ""
            if content and (current_id is None or current_id == message_id):
                result.text_parts.append(content)
            yield {
                "status": "loading",
                "content": content,
                "stream_event": [item],
                "metadata": metadata,
            }


def _parse_v3_message(
    event: dict[str, Any], *, message_id: str, thread_id: str
) -> dict[str, Any] | None:
    ids = {"message_id": message_id, "thread_id": thread_id}
    if event.get("event") == "content-block-delta":
        delta = event.get("delta")
        if not isinstance(delta, dict):
            return None
        text = delta.get("text")
        if delta.get("type") == "text-delta" and isinstance(text, str) and text:
            return {**ids, "type": "message_delta", "content_delta": text}
        reasoning = delta.get("reasoning")
        if delta.get("type") == "reasoning-delta" and isinstance(reasoning, str) and reasoning:
            return {**ids, "type": "message_delta", "reasoning_content_delta": reasoning}

    # 工具参数可能分片到达。等到块结束再发出完整调用。
    if event.get("event") == "content-block-finish":
        block = event.get("content")
        if isinstance(block, dict) and block.get("type") == "tool_call" and block.get("id"):
            return {
                **ids,
                "type": "tool_call",
                "tool_call_id": block["id"],
                "name": block.get("name"),
                "args": block.get("args", {}),
                "index": event.get("index") if isinstance(event.get("index"), int) else 0,
            }
    return None


def _parse_v2_message(
    message: Any, *, message_id: str, thread_id: str
) -> list[dict[str, Any]]:
    """兼容 AIMessage、AIMessageChunk 和旧版字典。"""
    if isinstance(message, AIMessage):
        message = message.model_dump()
    elif not isinstance(message, dict):
        message = {"content": str(message)}

    ids = {"message_id": str(message.get("id") or message_id), "thread_id": thread_id}
    extra = message.get("additional_kwargs")
    text = message.get("content")
    reasoning = message.get("reasoning_content")
    extra_reasoning = extra.get("reasoning_content") if isinstance(extra, dict) else None
    delta = {
        "content_delta": text if isinstance(text, str) else None,
        "reasoning_content_delta": reasoning if isinstance(reasoning, str) and reasoning else None,
        "additional_kwargs_reasoning_content": (
            extra_reasoning if isinstance(extra_reasoning, str) and extra_reasoning else None
        ),
    }
    items = []
    if any(delta.values()):
        items.append({**ids, "type": "message_delta", **delta})

    chunks = message.get("tool_call_chunks")
    if isinstance(chunks, list):
        for chunk in chunks:
            if not isinstance(chunk, dict):
                continue
            args = chunk.get("args")
            args = json.dumps(args, ensure_ascii=False) if isinstance(args, str) else None
            if chunk.get("id") or chunk.get("name") or args:
                items.append({
                    **ids,
                    "type": "tool_call",
                    "tool_call_id": str(chunk.get("id")),
                    "name": str(chunk.get("name")),
                    "args": args,
                    "index": chunk.get("index") or 0,
                })
    return items


def _normalize_tool_event_data(data: Any) -> Any:
    """从 Command 中取出与当前工具调用对应的 ToolMessage。"""
    if not isinstance(data, dict) or data.get("event") != "tool-finished":
        return data
    output = data.get("output")
    if not isinstance(output, Command) or not isinstance(output.update, dict):
        return data
    messages = output.update.get("messages")
    if isinstance(messages, list):
        for message in messages:
            if isinstance(message, ToolMessage) and message.tool_call_id == data.get("tool_call_id"):
                return {**data, "output": message}
    return data


def _json_safe(value: Any) -> Any:
    """同一份可序列化的工具数据供审计与前端使用。"""
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, dict):
        return {str(key): _json_safe(child) for key, child in value.items()}
    if isinstance(value, list | tuple | set):
        return [_json_safe(child) for child in value]
    if hasattr(value, "model_dump"):
        return _json_safe(value.model_dump())
    if is_dataclass(value):
        return _json_safe(asdict(value))
    return str(value)
