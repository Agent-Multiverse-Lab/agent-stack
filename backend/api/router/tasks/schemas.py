"""任务中心与定时计划的 HTTP 请求和响应。"""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from backend.agents.services.schedule_service import ScheduleCreate as ScheduleCreate

TaskStatus = Literal["pending", "running", "completed", "failed", "cancelled"]


class TaskView(BaseModel):
    task_id: str
    kb_id: str
    operation: str
    status: TaskStatus
    stage: str
    cancel_requested: bool
    attempts: int
    file_ids: list[str]
    file_names: dict[str, str]
    total: int
    completed: int
    failed: int
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class TaskListItem(TaskView):
    kb_name: str


class TaskSummary(BaseModel):
    status_counts: dict[TaskStatus, int]


class TaskDetail(TaskView):
    results: list[dict[str, Any]]
    report: dict[str, Any] | None


class ScheduleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class ScheduleOccurrenceView(BaseModel):
    occurrence_id: str
    scheduled_for: datetime
    status: Literal["dispatching", "submitted", "skipped", "cancelled", "failed"]
    error: str | None
    request_id: str | None
    request_status: str | None
    turn_id: str | None
    turn_status: str | None
    run_id: str | None
    created_at: datetime
    updated_at: datetime


class ScheduleView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    schedule_id: str
    thread_id: str
    agent_id: str
    query: str
    model_spec: str | None
    enabled: bool
    interval_minutes: int | None
    next_fire_at: datetime | None
    last_fire_at: datetime | None
    last_request_id: str | None
    last_error: str | None
    created_at: datetime
