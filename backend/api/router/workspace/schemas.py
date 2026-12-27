"""项目与用户工作区的 HTTP 请求和响应。"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from backend.services.workspace_service.files import SandboxFileContentResponse as SandboxFileContentResponse
from backend.services.workspace_service.files import SandboxWorkspaceEntry as SandboxWorkspaceEntry
from backend.services.workspace_service.files import SandboxWorkspaceResponse as SandboxWorkspaceResponse

ProjectName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]


class SandboxInstance(BaseModel):
    generation: str
    idle_seconds_left: int | None = None
    scope: Literal["user", "user-agent", "workdir", "run"]
    state: Literal["idle", "running", "releasing", "paused", "creating", "pausing", "resuming", "failed", "unknown"]


class SandboxActiveRun(BaseModel):
    id: str
    thread_id: str
    status: str


class SandboxStatus(BaseModel):
    provider: Literal["cube", "docker"]
    active_runs: list[SandboxActiveRun]
    busy: bool
    active_operations: int
    instances: list[SandboxInstance]
    unavailable: bool


class SandboxDisk(BaseModel):
    used_bytes: int = Field(ge=0)
    available_bytes: int = Field(ge=0)


class SandboxPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    execute_seconds: int = Field(gt=0, le=2**31 - 1)
    idle_seconds: int | None = Field(default=None, gt=0, le=2**31 - 1)


class DockerCommandResponse(BaseModel):
    command_id: str
    deadline: datetime
    cancel_requested: bool


class DockerRuntimeResponse(BaseModel):
    generation: str
    run_id: str
    thread_id: str
    status: Literal["idle", "running", "releasing"]
    commands: list[DockerCommandResponse]
    command_id: str | None
    deadline: datetime | None


class ProjectRequest(BaseModel):
    managed: Literal[False] = False
    name: ProjectName
    workdir_path: str = Field(min_length=1, max_length=1024)


class ProjectUpdateRequest(BaseModel):
    name: ProjectName | None = None
    pinned: bool | None = None


class HistoryCandidate(BaseModel):
    thread_id: str
    title: str
    agent_id: str
    workdir_path: str
    updated_at: datetime


class HistoryCandidates(BaseModel):
    items: list[HistoryCandidate]
    has_more: bool


class ProjectResponse(BaseModel):
    workdir_path: str | None = None
    project_id: str
    name: str
    pinned: bool
    pinned_at: datetime | None
    created_at: datetime
    updated_at: datetime


class SandboxFileRenameRequest(BaseModel):
    thread_id: str = Field(min_length=1)
    path: str = Field(min_length=1, max_length=4096)
    name: str = Field(min_length=1, max_length=255)


class WorkspaceCopyTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    thread_id: str = Field(min_length=1)
    destination: str = Field(min_length=1, max_length=4096)
    name: str = Field(min_length=1, max_length=255)


class WorkspaceFileCopy(WorkspaceCopyTarget):
    path: str = Field(min_length=1, max_length=4096)


class WorkspaceAttachmentCopy(WorkspaceCopyTarget):
    file_id: str = Field(min_length=1, max_length=36)


SandboxFileSaveAsRequest = WorkspaceFileCopy | WorkspaceAttachmentCopy


class SandboxFileUpdateRequest(BaseModel):
    thread_id: str = Field(min_length=1)
    path: str = Field(min_length=1, max_length=4096)
    content: str = Field(max_length=200_000)
    previous_content: str = Field(max_length=200_000)


class SandboxFileOperationResponse(BaseModel):
    path: str


class WorkspaceDirectoryRequest(BaseModel):
    path: str = Field(min_length=1, max_length=1035)
