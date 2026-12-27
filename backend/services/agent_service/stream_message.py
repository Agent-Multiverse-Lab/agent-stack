"""BaseAgent 向执行服务交付的单次图执行消息。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, is_dataclass
from typing import Any, ClassVar

from langchain_core.messages import ToolMessage
from langgraph.stream import ProtocolEvent
from langgraph.types import Command, StateSnapshot

from backend.services.agent_service.event_types import AgentSessionEventType as EventType

_MODEL_TYPES = {
    "message-start": EventType.MODEL_STARTED,
    "message-finish": EventType.MODEL_COMPLETED,
    "content-block-finish": EventType.CONTENT_BLOCK_DONE,
}
_TOOL_TYPES = {
    "tool-started": EventType.TOOL_STARTED,
    "tool-output-delta": EventType.TOOL_OUTPUT_DELTA,
    "tool-finished": EventType.TOOL_FINISHED,
    "tool-result": EventType.TOOL_RESULT,
    "tool-error": EventType.TOOL_ERROR,
}
_COMPRESSION_TYPES = {
    "started": EventType.COMPRESSION_STARTED,
    "completed": EventType.COMPRESSION_COMPLETED,
    "failed": EventType.COMPRESSION_FAILED,
}


@dataclass(frozen=True, slots=True)
class ModelEvent:
    type: EventType
    metadata: dict[str, Any] = field(default_factory=dict)
    message_id: str = ""
    delta: str = ""
    block: dict[str, Any] | None = None
    index: int = 0
    usage: dict[str, Any] | None = None
    attributes: dict[str, Any] = field(default_factory=dict)

    @property
    def source_id(self) -> str:
        return str(self.metadata.get("run_id") or self.metadata.get("langgraph_node") or "")

    @property
    def operation_id(self) -> str:
        return str(self.message_id or self.metadata.get("run_id") or "").strip()

    @classmethod
    def from_message(cls, message: dict[str, Any], metadata: dict[str, Any]) -> ModelEvent | None:
        kind = message.get("event")
        event_type = _MODEL_TYPES.get(kind)
        text = ""
        block = None
        if kind == "content-block-delta":
            delta = message.get("delta")
            if not isinstance(delta, dict):
                return None
            fields = delta.get("fields")
            if isinstance(fields, dict) and fields.get("type") in {"text-delta", "reasoning-delta", "thinking-delta"}:
                delta = fields
            if delta.get("type") == "text-delta":
                event_type = EventType.OUTPUT_TEXT_DELTA
                text = delta.get("text")
            elif delta.get("type") in {"reasoning-delta", "thinking-delta"}:
                event_type = EventType.REASONING_DELTA
                text = delta.get("reasoning") or delta.get("thinking") or delta.get("text")
            if not isinstance(text, str) or not text:
                return None
        elif kind == "content-block-finish":
            block = message.get("content")
            if not isinstance(block, dict):
                return None
            if block.get("type") == "tool_call" and block.get("id"):
                event_type = EventType.TOOL_CALL_ADDED
        if event_type is None:
            return None
        return cls(
            type=event_type,
            metadata=dict(metadata),
            message_id=str(message.get("id") or message.get("message_id") or ""),
            delta=text,
            block=block,
            index=message["index"] if isinstance(message.get("index"), int) else 0,
            usage=message.get("usage") if isinstance(message.get("usage"), dict) else None,
            attributes=dict(message.get("metadata") or {}),
        )


@dataclass(frozen=True, slots=True)
class ToolEvent:
    type: EventType
    tool_call_id: str
    tool_name: str = ""
    input: Any = None
    output: Any = None
    delta: Any = None
    message: str = ""

    @classmethod
    def from_data(cls, data: dict[str, Any]) -> ToolEvent | None:
        event_type = _TOOL_TYPES.get(data.get("event"))
        if event_type is None:
            return None
        data = _normalize_tool_event_data(data)
        return cls(
            type=event_type,
            tool_call_id=str(data.get("tool_call_id") or "").strip(),
            tool_name=str(data.get("tool_name") or "").strip(),
            input=json_safe(data.get("input")),
            output=json_safe(data.get("output")),
            delta=json_safe(data.get("delta")),
            message=str(data.get("message") or ""),
        )


@dataclass(frozen=True, slots=True)
class GraphEvent:
    type: EventType
    data: Any = None


@dataclass(frozen=True, slots=True)
class AgentCheckpoint:
    type: ClassVar[EventType] = EventType.CHECKPOINT
    checkpoint: StateSnapshot


@dataclass(frozen=True, slots=True)
class AgentStreamMessage:
    """seq 标识图内顺序，timestamp 是毫秒时间戳。最终快照没有图内位置。"""

    payload: ModelEvent | ToolEvent | GraphEvent | AgentCheckpoint
    namespace: tuple[str, ...] = ()
    seq: int | None = None
    timestamp: int | float | None = None
    event_id: str | None = None
    interrupts: tuple[Any, ...] = ()

    @property
    def type(self) -> EventType:
        return self.payload.type

    @property
    def has_position(self) -> bool:
        return self.seq is not None and self.timestamp is not None

    @classmethod
    def from_event(cls, event: ProtocolEvent) -> AgentStreamMessage | None:
        """只在图边界解释 LangGraph 协议。未声明的事件不会进入会话流。"""
        method, params = event["method"], event["params"]
        data = params["data"]
        payload: ModelEvent | ToolEvent | GraphEvent | None
        if method == "messages":
            message, metadata = data
            if not isinstance(message, dict):
                return None
            payload = ModelEvent.from_message(message, metadata or {})
        elif method == "tools":
            payload = ToolEvent.from_data(data)
        elif method == "values":
            payload = GraphEvent(EventType.STATE_UPDATED, data)
        elif method == "tasks":
            payload = GraphEvent(EventType.TASK_UPDATED, json_safe(data))
        elif method == "custom" and isinstance(data, dict) and data.get("type") == "s2c.context_compression":
            compression = _COMPRESSION_TYPES.get(data.get("status"))
            if compression is None:
                return None
            # 仅传递状态，归档路径和异常原文留在图内。
            payload = GraphEvent(compression)
        else:
            return None
        if payload is None:
            return None
        return cls(
            payload=payload,
            namespace=tuple(params.get("namespace") or ()),
            seq=event.get("seq"),
            timestamp=params.get("timestamp"),
            event_id=event.get("event_id"),
            interrupts=tuple(params.get("interrupts") or ()),
        )


def _normalize_tool_event_data(data: Any) -> Any:
    """从 Command 中取出与当前工具调用对应的 ToolMessage。"""
    if not isinstance(data, dict) or data.get("event") not in {"tool-finished", "tool-result"}:
        return data
    output = data.get("output")
    if isinstance(output, ToolMessage) and output.tool_call_id != data.get("tool_call_id"):
        raise ValueError("ToolMessage 与当前 tool_call_id 不匹配")
    if not isinstance(output, Command):
        return data
    update = output.update if isinstance(output.update, dict) else {}
    for message in update.get("messages") or ():
        if isinstance(message, ToolMessage) and message.tool_call_id == data.get("tool_call_id"):
            return {**data, "output": message}
    raise ValueError("工具 Command 缺少与 tool_call_id 匹配的 ToolMessage")


def json_safe(value: Any) -> Any:
    """同一份可序列化的工具数据供审计与前端使用。"""
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, dict):
        return {str(key): json_safe(child) for key, child in value.items()}
    if isinstance(value, list | tuple | set):
        return [json_safe(child) for child in value]
    if hasattr(value, "model_dump"):
        return json_safe(value.model_dump())
    if is_dataclass(value):
        return json_safe(asdict(value))
    return str(value)
