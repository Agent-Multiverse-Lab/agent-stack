"""知识任务中心的对外契约。"""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel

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
