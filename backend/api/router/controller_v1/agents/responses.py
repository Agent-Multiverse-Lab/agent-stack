"""将已接收和直接执行的会话请求转换为派发响应。"""

from backend.services.agent_service.execution.input_config import read_config_snapshot
from backend.services.agent_service.session_urls import run_events_url

from .schemas import QueuedAgentRunResponse, RejectedAgentRunResponse


def dispatch_response(run) -> dict:
    if isinstance(run, QueuedAgentRunResponse | RejectedAgentRunResponse):
        return run.model_dump()
    return {
        "run_id": run.id, "turn_id": run.turn_id, "thread_id": run.thread_id,
        "status": run.agent_status, "request_id": run.request_id, "model_spec": read_config_snapshot(run.run_metadata)["model_spec"],
        "stream_url": run_events_url(run.thread_id, run.id),
    }
