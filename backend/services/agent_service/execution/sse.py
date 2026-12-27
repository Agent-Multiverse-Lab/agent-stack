import json
from typing import Any

from backend.services.agent_service.event_types import AgentSessionEventType as EventType


def format_agent_run_sse(event_id: str, envelope: dict[str, Any]) -> str:
    """把 Agent Run Redis envelope 格式化为 SSE frame。"""

    event_type = str(envelope.get("event_type") or "message")
    payload = envelope.get("payload")
    # Redis 回放和数据库补发都经过此处，内部异常也可能嵌在 chunk 中。
    data: dict[str, Any]
    if event_type == EventType.FAILED:
        data = {"status": "failed", "error": "执行失败"}
    elif event_type == EventType.CANCELLED:
        data = {"status": "cancelled", "error": "执行已取消"}
    else:
        data = dict(payload) if isinstance(payload, dict) else {"payload": payload}
    data.update(
        scope="agent_run",
        type=event_type,
        run_id=envelope.get("run_id"),
        thread_id=envelope.get("thread_id"),
        created_at=envelope.get("created_at"),
    )
    return (
        f"id: {event_id}\n"
        f"event: {event_type}\n"
        f"data: {json.dumps(data, ensure_ascii=False)}\n\n"
    )
