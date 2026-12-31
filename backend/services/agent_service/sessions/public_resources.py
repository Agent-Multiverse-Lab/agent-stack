"""会话与轮次查询共用的运行状态和时间。"""

from datetime import datetime
from typing import Any

from backend.infrastructure.database.models import AgentRun, AgentSession, AgentTurn
from backend.services.agent_service.execution.input_config import SESSION_OPTIONS, read_config_snapshot
from backend.services.agent_service.session_urls import run_events_url

_FAILURE_KINDS = {
    "ExecutionTimeout": "timeout",
    "WorkerShutdownError": "unavailable",
    "LeaseExpired": "unavailable",
    "OrphanedExecution": "unavailable",
    "output_persistence_error": "save",
    "resume_error": "resume",
}


def run_response(run: AgentRun | None) -> dict[str, Any] | None:
    if run is None:
        return None
    metadata = dict(run.run_metadata or {})
    model_spec = read_config_snapshot(metadata).get("model_spec")
    visible = {key: metadata[key] for key in ("source", "stop_reason") if isinstance(metadata.get(key), str)}
    if run.agent_status == "failed":
        visible["failure_kind"] = _FAILURE_KINDS.get(getattr(run, "error_type", None), "unknown")
    return {
        "run_id": str(run.id),
        "turn_id": getattr(run, "turn_id", None),
        "run_type": str(run.run_type),
        "status": (
            "pending" if run.agent_status == "interrupted" and getattr(run, "error_type", None) == "cooperation_wait"
            and not metadata.get("next_run_id") else str(run.agent_status)
        ),
        "created_by_run_id": (
            str(run.created_by_run_id) if run.created_by_run_id is not None else None
        ),
        "model_spec": model_spec if isinstance(model_spec, str) else None,
        "metadata": visible,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
    }


def resume_response(run: AgentRun) -> dict[str, Any]:
    return {
        "run_id": run.id,
        "turn_id": getattr(run, "turn_id", None),
        "run_type": run.run_type,
        "created_by_run_id": run.created_by_run_id,
        "thread_id": run.thread_id,
        "status": run.agent_status,
        "request_id": run.request_id,
        "model_spec": read_config_snapshot(run.run_metadata)["model_spec"],
        "stream_url": (
            run_events_url(run.thread_id, run.id)
        ),
    }


def public_run(run: AgentRun | None) -> dict | None:
    """轮次资源只公开运行标识与时间，隐藏内部配置。"""
    result = run_response(run)
    if result:
        metadata = result.pop("metadata")
        if "failure_kind" in metadata:
            result["metadata"] = {"failure_kind": metadata["failure_kind"]}
    return result


def turn_core(turn: AgentTurn, run: AgentRun | None, started_at: datetime | None) -> dict:
    """当前执行和最终执行各自使用持久指针，协作等待不要求人工操作。"""
    status = turn.status
    if status == "waiting":
        status = "in_progress" if (turn.waitpoint or {}).get("kind") == "cooperation" else "requires_action"
    elif status == "running":
        status = "queued" if run and run.agent_status == "pending" else "in_progress"
    elif status == "cancel_requested":
        status = "in_progress"
    return {
        "id": turn.id,
        "status": status,
        "created_at": turn.created_at,
        "started_at": started_at,
        "completed_at": turn.finished_at,
        "current_run_id": turn.current_run_id,
        "current_run": public_run(run),
        "result_run_id": turn.result_run_id,
        "waitpoint": turn.waitpoint,
        "cancellation_pending": turn.status == "cancel_requested",
    }


def thread_summary(
    agent_session: AgentSession, view=None,
) -> dict[str, Any]:
    """构建对话列表和详情共用字段。"""
    return {
        "current_turn": turn_core(*view) if view else None,
        "thread_id": str(agent_session.thread_id),
        "project_id": agent_session.project_id,
        "workdir_path": agent_session.workdir_path,
        "pinned": agent_session.pinned_at is not None,
        "pinned_at": agent_session.pinned_at,
        "title": str(agent_session.title),
        "agent_id": str(agent_session.agent_id),
        "metadata": dict(agent_session.agent_session_metadata or {}),
        "config_snapshot": {key: agent_session.config_snapshot[key] for key in SESSION_OPTIONS if key in agent_session.config_snapshot},
        "created_at": agent_session.created_at,
        "updated_at": agent_session.updated_at,
    }
