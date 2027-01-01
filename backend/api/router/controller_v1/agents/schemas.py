"""公开 Agent 目录、会话、轮次和附件的请求与响应模型。"""

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import Header
from pydantic import BaseModel, Field

from backend.services.agent_service.event_types import AgentSessionCommandType
from backend.services.agent_service.schemas import AgentResponse as AgentResponse
from backend.services.agent_service.schemas import AgentRunRequestViewResponse as AgentRunRequestViewResponse
from backend.services.agent_service.schemas import AnswerFeedbackValue as AnswerFeedbackValue
from backend.services.agent_service.schemas import QueuedAgentRunResponse as QueuedAgentRunResponse
from backend.services.agent_service.schemas import QueueStateResponse
from backend.services.agent_service.schemas import RejectedAgentRunResponse as RejectedAgentRunResponse
from backend.services.agent_service.schemas import ThreadQueueSnapshotResponse as ThreadQueueSnapshotResponse

CommandKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128, pattern=r"\S")]
Identifier = Annotated[str, Field(min_length=1, max_length=128)]


class WireModel(BaseModel, extra="forbid"):
    pass


class InputText(WireModel):
    type: Literal["input_text"]
    text: str


class InputImage(WireModel):
    type: Literal["input_image"]
    image_url: str = Field(min_length=1)


class InputMessage(WireModel):
    role: Literal["user"]
    content: list[InputText | InputImage]


class MessageOptions(WireModel):
    mode: Literal["follow_up", "steer", "reject"] = "follow_up"
    model: str | None = None
    attachment_file_ids: list[Identifier] = Field(default_factory=list)
    skills: list[Identifier] | None = None
    preload_skills: list[Identifier] | None = None
    tool_approval_mode: Literal["default", "always_trust"] | None = None


class MessageEvent(WireModel):
    type: Literal[AgentSessionCommandType.MESSAGE]
    input: list[InputMessage] = Field(min_length=1, max_length=1)
    options: MessageOptions = Field(default_factory=MessageOptions)


class Answer(WireModel):
    type: Literal["answer"]
    answers: dict[str, str] = Field(min_length=1)


class ResumeEvent(WireModel):
    type: Literal[AgentSessionCommandType.RESUME]
    turn_id: Identifier | None = None
    expected_run_id: Identifier
    waitpoint_id: Identifier | None = None
    root_thread_id: Identifier | None = None
    response: Answer


class TreeControlEvent(WireModel):
    type: Literal[AgentSessionCommandType.TREE_STOP, AgentSessionCommandType.TREE_CONTINUE]


class CancelEvent(WireModel):
    type: Literal[AgentSessionCommandType.CANCEL]
    root_thread_id: Identifier | None = None
    turn_id: Identifier | None = None
    expected_run_id: Identifier


class ContinueEvent(WireModel):
    type: Literal[AgentSessionCommandType.CONTINUE]


class InputControlEvent(WireModel):
    type: Literal[AgentSessionCommandType.PROMOTE, AgentSessionCommandType.CANCEL_INPUT]
    input_id: Identifier


SessionEvent = Annotated[
    MessageEvent | ResumeEvent | CancelEvent | ContinueEvent | InputControlEvent | TreeControlEvent,
    Field(discriminator="type"),
]


class SessionEventCreate(WireModel):
    events: list[SessionEvent] = Field(min_length=1, max_length=1)


class SessionConfig(WireModel):
    """会话默认值的公开部分，未填写的字段沿用已有配置。"""

    model_spec: str | None = Field(default=None, min_length=1, max_length=512)
    skills: list[Identifier] | None = None
    preload_skills: list[Identifier] = Field(default_factory=list)


class ThreadRequest(WireModel):
    """创建顶层对话的请求。"""

    title: str | None = None
    agent_id: str
    metadata: dict[str, Any] | None = None
    config_snapshot: SessionConfig | None = None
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
    workdir_path: str | None = None
    pinned: bool = False
    pinned_at: datetime | None = None
    agent_id: str
    config_snapshot: SessionConfig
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
    """等待当前用户回答的提问或工具审批。"""

    name: str = "ask_user"
    created_by_run_id: str
    questions: list[dict[str, Any]]


class CooperationQuestion(InteractionRequired):
    waitpoint_id: str


class CooperationSession(BaseModel):
    thread_id: str
    root_thread_id: str
    parent_thread_id: str | None
    agent_id: str
    agent_slug: str
    title: str | None
    project_id: str | None
    name: str
    path: str
    status: str
    turn_id: str | None
    run_id: str | None
    waiting_for: str | None
    pending_interaction: CooperationQuestion | None
    has_pending_input: bool
    queue_paused: bool


class CooperationTree(BaseModel):
    root_thread_id: str
    sessions: list[CooperationSession]
    stopped: bool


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


class ModelUsageResponse(BaseModel):
    """单次模型调用的用量，明细已包含在对应的输入或输出中。"""

    input_tokens: int
    output_tokens: int
    total_tokens: int
    cache_read_tokens: int | None = None
    reasoning_tokens: int | None = None


class ThreadMessageResponse(BaseModel):
    """指定对话中的持久化消息。"""

    message_id: int
    can_rate: bool = False
    feedback: AnswerFeedbackValue | None = None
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
    is_model_operation: bool = False
    usage: ModelUsageResponse | None = None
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

    model_config = {"extra": "forbid"}

    title: str | None = Field(default=None, max_length=255)
    pinned: bool | None = None
    metadata: dict[str, Any] | None = None
    config_snapshot: SessionConfig | None = None


class AttachmentItem(BaseModel):
    """附件页面中的一个文件。"""

    file_id: str
    file_name: str
    suffix: str
    content_type: str
    file_size: int
    category: str
    access_url: str
    created_at: datetime
    updated_at: datetime


class AttachmentListResponse(BaseModel):
    """附件列表的一页数据。"""

    items: list[AttachmentItem]
    next_before_id: int | None


class AttachmentRenameRequest(BaseModel):
    """修改附件展示文件名。"""

    file_name: str = Field(min_length=1, max_length=255)


class UploadedAttachmentResponse(BaseModel):
    """上传成功的用户附件。"""

    file_id: str
    file_name: str
    content_type: str
    file_size: int
    bucket_name: str
    object_name: str
    access_url: str
