"""Skill 管理接口。安装只接受服务端签发的草稿 ID。"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints

Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
AgentSlugs = Annotated[list[Identifier], Field(max_length=128)]
UserIds = Annotated[list[Identifier], Field(max_length=512)]


class SkillInstall(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_slugs: AgentSlugs
    allowed_uids: UserIds | None = None
    enabled: StrictBool = True


class SkillPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: str = Field(min_length=1, max_length=32)
    enabled: StrictBool | None = None
    agent_slugs: AgentSlugs | None = None
    allowed_uids: UserIds | None = None
    content: str | None = Field(default=None, max_length=262144)
    files: dict[str, str | None] | None = Field(default=None, max_length=128)


class BuiltinSkillSummary(BaseModel):
    """仅用于 Agent 可用清单，内置目录没有安装记录。"""

    slug: str
    name: str
    description: str
    source_type: Literal["builtin"] = "builtin"


class SkillSummary(BaseModel):
    slug: str
    name: str
    description: str
    visibility: Literal["private", "shared"]
    source_type: str
    enabled: bool
    version: str | None
    content_hash: str | None
    revision: str
    agent_slugs: list[str]
    can_manage: bool
    updated_at: datetime


class SkillDetail(SkillSummary):
    content: str
    files: list[str]
    allowed_uids: list[str] | None = None


class SkillDraft(BaseModel):
    id: str
    slug: str
    description: str
    version: str | None
    content_hash: str
    content: str
    files: list[str]
    expires_at: datetime
