"""Project 管理接口契约。"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

ProjectName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]


class WorkdirRequest(BaseModel, extra="forbid"):
    mode: Literal["linked"]
    path: str = Field(min_length=1, max_length=1024)


class ProjectRequest(BaseModel, extra="forbid"):
    name: ProjectName
    request_id: str = Field(min_length=1, max_length=128)
    workdir: WorkdirRequest


class ProjectUpdateRequest(BaseModel, extra="forbid"):
    name: ProjectName | None = None
    pinned: bool | None = None


class ProjectResponse(BaseModel):
    workdir_path: str
    directory_mode: Literal["linked", "managed"]
    project_id: str
    name: str
    pinned: bool
    pinned_at: datetime | None
    created_at: datetime
    updated_at: datetime
