"""Thread 接口的请求与响应 Schema。"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from backend.api.entities.agent import QueueStateResponse


class ThreadRequest(BaseModel):
    """创建顶层对话的请求。"""

    title: str | None = None
    agent_id: str
    metadata: dict[str, Any] | None = None
    project_id: str | None = Field(default=None, min_length=1, max_length=64)


class ThreadTitleRequest(BaseModel):
    """首条问题的标题生成请求。"""

    query: str = Field(min_length=1, max_length=2000)


class ThreadTitleResponse(BaseModel):
    """模型生成的简短标题。"""

    title: str


class TurnRunResponse(BaseModel):
    """轮次中的执行段不公开内部执行配置。"""

    run_id: str
    turn_id: str
    run_type: str
    status: str
    created_by_run_id: str | None
    model_spec: str | None
    started_at: datetime | None
    finished_at: datetime | None


class TurnSummaryResponse(BaseModel):
    id: str
    status: str
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    current_run_id: str | None
    current_run: TurnRunResponse | None
    result_run_id: str | None
    waitpoint: dict[str, Any] | None
    cancellation_pending: bool


class ThreadSummaryResponse(BaseModel):
    """对话列表与详情共用的基础信息。"""

    thread_id: str
    current_turn: TurnSummaryResponse | None = None
    title: str
    project_id: str | None = None
    pinned: bool = False
    pinned_at: datetime | None = None
    agent_id: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class ThreadResponse(ThreadSummaryResponse):
    """创建成功后的对话信息。"""

    uid: str


class ThreadRunMetadataResponse(BaseModel):
    """一条消息对应的 Agent Run 元数据。"""

    run_id: str
    turn_id: str | None = None
    run_type: str
    status: str
    created_by_run_id: str | None
    model_spec: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    started_at: datetime | None
    finished_at: datetime | None


class InteractionRequired(BaseModel):
    """等待当前用户回答的 ask_user 问题。"""

    name: str = "ask_user"
    created_by_run_id: str
    questions: list[dict[str, Any]]


class ThreadMessageAttachmentResponse(BaseModel):
    """历史消息引用的附件。"""

    file_id: str
    file_name: str
    content_type: str
    file_size: int
    available: bool
    access_url: str | None


class ThreadToolCallResponse(BaseModel):
    tool_call_id: str
    name: str
    args: dict[str, Any]
    status: str
    output: Any = None
    error: str | None = None


class ThreadMessageResponse(BaseModel):
    """指定对话中的持久化消息。"""

    message_id: int
    role: str
    content: str
    reasoning_content: str = ""
    tool_calls: list[ThreadToolCallResponse] = Field(default_factory=list)
    agent_state: dict[str, Any] | None = None
    image_content: str | None
    message_type: str
    status: str
    request_id: str | None
    sequence: int | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: int | None = None
    execution_status: str | None = None
    run: ThreadRunMetadataResponse | None
    attachments: list[ThreadMessageAttachmentResponse] = Field(
        default_factory=list
    )
    created_at: datetime
    updated_at: datetime


class TurnUsageResponse(BaseModel):
    available: bool
    complete: bool
    operations: int
    missing_operations: int
    input_tokens: int
    output_tokens: int
    total_tokens: int


class TurnResponse(TurnSummaryResponse):
    thread_id: str
    runs: list[TurnRunResponse]
    output: ThreadMessageResponse | None
    usage: TurnUsageResponse
    error: dict[str, str | None] | None


class TurnListResponse(BaseModel):
    data: list[TurnSummaryResponse]
    first_id: str | None
    last_id: str | None
    has_more: bool


class TurnItemsResponse(BaseModel):
    messages: list[ThreadMessageResponse]
    next_before_message_id: int | None


class ThreadListResponse(BaseModel):
    """对话列表游标页。"""

    items: list[ThreadSummaryResponse]
    next_cursor: str | None


class QueuedRunRequestItem(BaseModel):
    """会话等待区中尚未晋升为 Run 的排队请求。"""

    request_id: str
    dispatch_policy: str
    queue_seq: int | None = None
    model_spec: str
    content: str
    created_at: datetime


class ThreadDetailResponse(BaseModel):
    """对话及其一页消息历史。"""

    thread: ThreadSummaryResponse
    messages: list[ThreadMessageResponse]
    next_before_message_id: int | None
    active_run: ThreadRunMetadataResponse | None
    pending_interaction: InteractionRequired | None
    queued_requests: list[QueuedRunRequestItem] = Field(default_factory=list)
    queue_state: QueueStateResponse = Field(default_factory=QueueStateResponse)


class ThreadUpdateRequest(BaseModel):
    """更新当前用户拥有的对话。"""

    title: str | None = Field(default=None, max_length=255)
    project_id: str | None = Field(default=None, min_length=1, max_length=64)
    pinned: bool | None = None
    metadata: dict[str, Any] | None = None
