"""Workspace API schemas."""

from pydantic import BaseModel, Field


class WorkspaceEntry(BaseModel):
    name: str
    path: str
    kind: str
    size: int | None = None
    modified_at: str = ""
    file_type: str | None = None


class WorkspaceResponse(BaseModel):
    thread_id: str | None
    root: str
    path: str
    entries: list[WorkspaceEntry] = Field(default_factory=list)


class WorkspaceFileContentResponse(BaseModel):
    thread_id: str | None
    path: str
    content: str
    encoding: str = "utf-8"
    truncated: bool = False


class WorkspaceDirectoryRequest(BaseModel, extra="forbid"):
    thread_id: str | None = Field(default=None, min_length=1)
    path: str = Field(min_length=1, max_length=4096)


class WorkspaceFileRenameRequest(BaseModel, extra="forbid"):
    thread_id: str | None = Field(default=None, min_length=1)
    path: str = Field(min_length=1, max_length=4096)
    name: str = Field(min_length=1, max_length=255)


class WorkspaceFileUpdateRequest(BaseModel, extra="forbid"):
    thread_id: str | None = Field(default=None, min_length=1)
    path: str = Field(min_length=1, max_length=4096)
    content: str = Field(max_length=200_000)
    previous_content: str = Field(max_length=200_000)


class WorkspaceFileOperationResponse(BaseModel):
    path: str
