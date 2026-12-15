"""定时计划、知识任务中心的对外契约。"""

from datetime import datetime
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class ScheduleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    thread_id: str = Field(min_length=1, max_length=64)
    query: str = Field(min_length=1, max_length=32000)
    model_spec: str | None = Field(default=None, min_length=1, max_length=512)
    start_at: AwareDatetime
    interval_minutes: int | None = Field(default=None, ge=1, le=525600, description="省略时仅执行一次")


class ScheduleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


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


class TaskDetail(TaskView):
    results: list[dict[str, Any]]
    report: dict[str, Any] | None
