"""Agent 接口的请求与响应 Schema。"""

from datetime import datetime
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
)


class AgentContext(BaseModel):
    """Agent 运行上下文配置。"""

    system_prompt: str
    provider_id: str
    model: str
    summary_threshold: int
    summary_keep_messages: int
    summary_prompt: str
    summary_tool_result_token_limit: int
    tools: list[Any]
    mcps: list[str]
    skill_root: str | None


class AgentResponse(BaseModel):
    """Agent 领域实体响应。"""

    id: str
    name: str
    description: str
    is_subagent: bool
    enabled: bool
    context: AgentContext | None = None


class AgentTurnResponse(BaseModel):
    """一次用户任务的当前主 Run 和清理进度。"""

    turn_id: str
    run_id: str
    status: str
    sandbox_pending: bool
    active_child: bool


class AgentRunCreateRequest(BaseModel):
    """创建 Agent Run 的请求。"""

    query: str | None = Field(default=None, description="问题")
    agent_id: str = Field(default=..., description="Agent 标识")
    thread_id: str = Field(default=..., description="对话 thread_id")
    model_spec: str | None = Field(
        default=None,
        description="可选模型标识（provider_id:model_id）；省略时沿用会话绑定模型",
    )
    dispatch_policy: Literal["enqueue", "reject", "steer"] = "enqueue"
    request_metadata: dict[str, Any] = Field(
        default_factory=dict,
        description="请求元数据：type（chat/resume）、request_id、attachment_file_ids、resume.answers",
    )
    image_content: str | None = Field(None, description="图像文件")


class QueueStateResponse(BaseModel):
    """会话等待区的派生状态投影。"""

    status: Literal["idle", "running", "interrupted", "paused", "ready"] = "idle"
    paused_reason: Literal["failed", "cancelled"] | None = None
    blocking_run_id: str | None = None
    can_continue: bool = False


class QueuedAgentRunResponse(BaseModel):
    """等待区 202 排队响应。"""

    run_id: None = None
    thread_id: str
    status: Literal["queued"] = "queued"
    dispatch_policy: Literal["enqueue", "reject", "steer"]
    request_id: str
    model_spec: str | None = None
    queue_position: int = 1
    steering_run_id: str | None = None
    stream_url: None = None
    request_events_url: str | None = None

    @classmethod
    def from_request(
        cls,
        request: Any,
        active_run: Any | None = None,
        *,
        queue_position: int = 1,
    ) -> Self:
        config = dict(request.agent_request_config or {})
        request_id = str(request.request_id)
        return cls(
            thread_id=str(request.thread_id),
            dispatch_policy=request.dispatch_policy,
            request_id=request_id,
            model_spec=config.get("model_spec"),
            queue_position=queue_position,
            steering_run_id=(
                str(active_run.id)
                if active_run is not None and request.dispatch_policy == "steer"
                else None
            ),
            request_events_url=f"/api/agent/runs/requests/{request_id}/events",
        )


class RejectedAgentRunResponse(BaseModel):
    """`dispatch_policy = "reject"` 未能立即派发时的持久化响应。"""

    run_id: None = None
    thread_id: str
    status: Literal["rejected"] = "rejected"
    dispatch_policy: Literal["reject"] = "reject"
    request_id: str
    model_spec: None = None
    queue_position: int = 0
    steering_run_id: None = None
    stream_url: None = None
    request_events_url: None = None
    error: str | None = None

    @classmethod
    def from_request(cls, request: Any) -> Self:
        return cls(
            thread_id=str(request.thread_id),
            request_id=str(request.request_id),
            error=str(request.error) if request.error is not None else None,
        )


class AgentRunRequestViewResponse(BaseModel):
    """单条 AgentRunRequest 视图（用于请求查询与线程队列快照）。"""

    request_id: str
    thread_id: str
    agent_id: str
    dispatch_policy: str
    status: str
    queue_seq: int | None = None
    queue_position: int | None = None
    model_spec: str | None = None
    content: str = ""
    run_id: str | None = None
    stream_url: str | None = None
    request_events_url: str | None = None
    error: str | None = None
    created_at: datetime
    dispatched_at: datetime | None = None
    updated_at: datetime


class ThreadQueueSnapshotResponse(BaseModel):
    """线程等待区请求列表与派生状态快照。"""

    requests: list[AgentRunRequestViewResponse] = Field(default_factory=list)
    queue: QueueStateResponse = Field(default_factory=QueueStateResponse)


class AgentUpdateRequest(BaseModel):
    """只更新数据库 Agent 的基础展示字段和启用状态。"""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)] | None = None
    description: str | None = None
    enabled: StrictBool | None = None
